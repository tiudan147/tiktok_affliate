"""Automatic KOL curation, promotion, downgrade, and pruning logic."""

from __future__ import annotations

import math
from pathlib import Path
import statistics
import time

from src.agent1_scout.models import InitialCredibilityReport, KolRecord, KolStatus, VideoCandidate
from src.agent1_scout.repository import ScoutRepository
from src.common.config import KolLifecycleConfig, VideoFilterConfig, update_keyword


class KolManager:
    """Manages KOL lifecycle transitions based on video scan performance."""

    def __init__(self, repo: ScoutRepository, cfg: KolLifecycleConfig) -> None:
        self.repo = repo
        self.cfg = cfg

    def register_candidate(
        self,
        sec_uid: str,
        nickname: str = "",
        profile_url: str = "",
        niche: str = "fashion",
        source: str = "video_seed",
        trusted: bool = False,
        reactivate: bool = False,
        now_ts: int | None = None,
    ) -> tuple[KolRecord | None, str]:
        """Register a potential KOL; skip if already pruned unless `reactivate=True`."""
        if not sec_uid:
            return None, "missing_sec_uid"

        existing = self.repo.get_kol(sec_uid)
        if existing is not None:
            if existing.status == KolStatus.INACTIVE and not reactivate:
                return existing, "ignored_inactive"
            if existing.status == KolStatus.PAUSED:
                return existing, "ignored_paused"
            if trusted and existing.status != KolStatus.TRUSTED:
                self.repo.set_kol_status(sec_uid, KolStatus.TRUSTED, note="manual_promote")
                return self.repo.get_kol(sec_uid), "promoted"
            return existing, "already_exists"

        initial_status = KolStatus.TRUSTED if trusted else KolStatus.TRIAL
        record, _ = self.repo.upsert_kol(
            sec_uid=sec_uid,
            nickname=nickname,
            profile_url=profile_url,
            niche=niche,
            status=initial_status,
            source=source,
            now_ts=now_ts,
        )
        return record, "created"

    def assess_initial_credibility(
        self,
        candidates: list[VideoCandidate],
        filter_cfg: VideoFilterConfig,
        *,
        follower_count: int = 0,
        now_ts: int | None = None,
    ) -> InitialCredibilityReport:
        """Profile a newly scanned KOL from its ~20 recent posts before trial judgement."""
        ts = now_ts if now_ts is not None else int(time.time())
        total_posts = len(candidates)
        if total_posts == 0:
            return InitialCredibilityReport(score=0.0, tier="LOW", follower_count=follower_count)

        clean_video_count = 0
        niche_reject_count = 0
        boost_match_count = 0
        niche_match_count = 0
        hd_count = 0
        clean_diggs: list[int] = []
        clean_collects: list[int] = []
        all_diggs: list[int] = []
        all_collects: list[int] = []
        newest_ts = 0

        reject_kws = [kw.lower() for kw in filter_cfg.reject_keywords]
        boost_kws = [kw.lower() for kw in filter_cfg.boost_keywords]
        wall_niche_kws = [kw.lower() for kw in (filter_cfg.niche_keywords + filter_cfg.boost_keywords)]

        for cand in candidates:
            meta = cand.metadata
            all_diggs.append(meta.digg_count)
            all_collects.append(meta.collect_count)
            if meta.create_time > newest_ts:
                newest_ts = meta.create_time

            desc_lower = meta.desc.lower()
            has_reject = any(kw in desc_lower for kw in reject_kws)
            if has_reject:
                niche_reject_count += 1
            if any(kw in desc_lower for kw in boost_kws):
                boost_match_count += 1
            if wall_niche_kws and any(kw in desc_lower for kw in wall_niche_kws):
                niche_match_count += 1

            dur_sec = meta.duration_ms / 1000.0
            is_vertical = meta.width == 0 or meta.height == 0 or meta.height > meta.width
            is_res_ok = (
                meta.width == 0
                or meta.height == 0
                or (meta.width >= filter_cfg.min_width and meta.height >= filter_cfg.min_height)
            )
            if (
                not cand.is_slideshow
                and not cand.is_ads
                and bool(meta.play_urls)
                and dur_sec >= filter_cfg.min_duration_sec
                and dur_sec <= filter_cfg.max_duration_sec
                and (is_vertical or not filter_cfg.require_vertical)
                and is_res_ok
                and not has_reject
            ):
                clean_video_count += 1
                clean_diggs.append(meta.digg_count)
                clean_collects.append(meta.collect_count)
                if meta.width >= 1080 and meta.height >= 1920:
                    hd_count += 1

        ref_diggs = clean_diggs or all_diggs
        ref_collects = clean_collects or all_collects
        median_digg = int(statistics.median(ref_diggs)) if ref_diggs else 0
        median_collect = int(statistics.median(ref_collects)) if ref_collects else 0

        video_ratio = clean_video_count / total_posts
        video_pts = video_ratio * max(0.0, self.cfg.credibility_weight_video)
        w_niche = max(0.0, self.cfg.credibility_weight_niche)
        niche_pts = min(1.0, boost_match_count / max(1, min(total_posts, 6))) * w_niche
        w_eng = max(0.0, self.cfg.credibility_weight_engagement)
        eng_pts = (
            min(w_eng, math.log10(max(1.0, median_digg + median_collect * 4.0)) * (w_eng / 4.0))
            if w_eng > 0
            else 0.0
        )
        w_hd = max(0.0, self.cfg.credibility_weight_hd)
        hd_pts = ((hd_count / clean_video_count) * w_hd) if clean_video_count > 0 else 0.0

        w_fresh = max(0.0, self.cfg.credibility_weight_freshness)
        if newest_ts > 0:
            age_days = max(0.0, (ts - newest_ts) / 86400.0)
            fresh_factor = 1.0 if age_days <= 7 else (0.7 if age_days <= 21 else (0.3 if age_days <= 45 else 0.0))
        else:
            fresh_factor = 0.5
        fresh_pts = fresh_factor * w_fresh

        w_scale = max(0.0, self.cfg.credibility_weight_scale)
        if follower_count >= 50_000:
            scale_factor = 1.0
        elif follower_count >= 10_000:
            scale_factor = 0.7
        elif follower_count >= 2_000:
            scale_factor = 0.4
        elif follower_count > 0:
            scale_factor = 0.0
        else:
            scale_factor = 0.5  # Neutral when API payload omits follower count
        scale_pts = scale_factor * w_scale

        penalty = niche_reject_count * max(0.0, self.cfg.credibility_reject_penalty)
        raw_score = video_pts + niche_pts + eng_pts + hd_pts + fresh_pts + scale_pts - penalty
        score = round(max(0.0, min(100.0, raw_score)), 2)

        is_mostly_non_video = total_posts >= 5 and clean_video_count * 4 < total_posts
        max_rejects = max(1, int(self.cfg.credibility_max_reject_hits))
        is_off_niche = (
            niche_reject_count >= max_rejects
            or (total_posts >= 5 and niche_reject_count * 3 >= total_posts)
            or (
                bool(filter_cfg.niche_keywords)
                and total_posts >= 5
                and niche_match_count * 3 < total_posts
            )
        )
        if clean_video_count == 0 or is_mostly_non_video or is_off_niche or score < self.cfg.credibility_low_max:
            tier = "LOW"
        elif niche_reject_count == 0 and (clean_video_count >= 2 or clean_video_count == total_posts) and score >= self.cfg.credibility_high_min:
            tier = "HIGH"
        else:
            tier = "MEDIUM"

        return InitialCredibilityReport(
            score=score,
            tier=tier,
            follower_count=follower_count,
            total_posts=total_posts,
            clean_video_count=clean_video_count,
            niche_reject_count=niche_reject_count,
            boost_match_count=boost_match_count,
            hd_count=hd_count,
            median_digg=median_digg,
            median_collect=median_collect,
        )

    def project_after_scan(
        self,
        kol: KolRecord,
        *,
        accepted_in_run: int,
        rejected_in_run: int,
        latest_video_time: int,
        avg_accepted_score: float = 0.0,
        niche_rejected_in_run: int | None = None,
        credibility_tier: str = "",
        now_ts: int | None = None,
    ) -> tuple[str, float, int, int, int, int, str]:
        """Compute next (status, trust_score, total_accepted, total_rejected, bad_runs, newest_vid_ts, note)."""
        ts = now_ts if now_ts is not None else int(time.time())
        total_accepted = kol.accepted_count + accepted_in_run
        total_rejected = kol.rejected_count + rejected_in_run
        newest_vid_ts = max(kol.last_video_time, latest_video_time)
        tier = credibility_tier or kol.credibility_tier
        effective_niche_reject = (
            rejected_in_run if niche_rejected_in_run is None else niche_rejected_in_run
        )

        if accepted_in_run > 0:
            bad_runs = 0
            gain = min(20.0, accepted_in_run * 8.0)
            if avg_accepted_score >= 65.0:
                gain += 4.0
            if rejected_in_run == 0:
                # Extra clean-run reward widens the gap vs noisy KOLs
                gain += 3.0
            trust_score = min(100.0, kol.trust_score + gain)
        elif rejected_in_run > 0:
            # Trusted KOLs keep their standing when non-niche skips (e.g., occasional slideshows/short clips) occur.
            if (
                kol.status == KolStatus.TRUSTED
                and effective_niche_reject == 0
                and self.cfg.trusted_bypass_engagement
            ):
                bad_runs = kol.consecutive_bad_runs
                trust_score = kol.trust_score
            else:
                bad_runs = kol.consecutive_bad_runs + 1
                penalty_base = (
                    effective_niche_reject
                    if (kol.status == KolStatus.TRUSTED and niche_rejected_in_run is not None)
                    else rejected_in_run
                )
                trust_score = max(0.0, kol.trust_score - min(12.0, penalty_base * 3.0))
        else:
            bad_runs = kol.consecutive_bad_runs
            trust_score = kol.trust_score

        new_status = kol.status
        note = ""

        stale_days = ((ts - newest_vid_ts) / 86400.0) if newest_vid_ts > 0 else 0.0
        total_eval = total_accepted + total_rejected
        consistent_quality = total_eval < 5 or (total_accepted * 2 >= total_rejected)
        raw_collapsed = total_eval >= 8 and (total_accepted * 5 < total_rejected)

        if tier == "LOW":
            collapsed_quality = raw_collapsed or (effective_niche_reject >= 3 and total_accepted <= 1)
        elif (
            tier in ("HIGH", "MEDIUM")
            and niche_rejected_in_run is not None
            and effective_niche_reject < self.cfg.credibility_max_reject_hits
            and accepted_in_run >= 1
        ):
            # Verified video creators (HIGH/MEDIUM, below max reject_keywords) with >=1 passing hit
            # keep their trial chance and download their strong videos instead of kol_failed_trial.
            collapsed_quality = False
        elif tier == "HIGH" and effective_niche_reject == 0 and total_accepted >= 1:
            collapsed_quality = False
        elif niche_rejected_in_run is not None and effective_niche_reject == 0 and accepted_in_run >= 2:
            # A newcomer yielding 2+ clean passing videos with 0 off-niche flags stays alive to be tested.
            collapsed_quality = False
        else:
            collapsed_quality = raw_collapsed

        if kol.status == KolStatus.TRIAL:
            if collapsed_quality or (
                total_rejected >= self.cfg.trial_max_rejected and total_accepted == 0
            ) or bad_runs >= self.cfg.consecutive_bad_runs_to_prune:
                new_status = KolStatus.INACTIVE
                note = "pruned_low_quality_trial"
            elif (
                total_accepted >= self.cfg.trial_promote_min_accepted and consistent_quality
            ) or (
                tier == "HIGH"
                and effective_niche_reject == 0
                and total_accepted >= self.cfg.trial_promote_min_accepted
            ):
                new_status = KolStatus.TRUSTED
                note = (
                    "auto_promoted_high_credibility"
                    if tier == "HIGH" and not consistent_quality
                    else "auto_promoted_from_trial"
                )

        elif kol.status == KolStatus.TRUSTED:
            trusted_niche_collapsed = (
                effective_niche_reject >= 3 and effective_niche_reject > accepted_in_run
                if (niche_rejected_in_run is not None and self.cfg.trusted_bypass_engagement)
                else collapsed_quality
            )
            if trusted_niche_collapsed:
                new_status = KolStatus.INACTIVE
                note = "pruned_untrusted_off_niche"
            elif (
                bad_runs >= self.cfg.consecutive_bad_runs_to_downgrade
                or stale_days >= self.cfg.stale_days_to_downgrade
            ):
                new_status = KolStatus.DOWNGRADED
                note = (
                    "downgraded_stale"
                    if stale_days >= self.cfg.stale_days_to_downgrade
                    else "downgraded_low_quality"
                )

        elif kol.status == KolStatus.DOWNGRADED:
            if (
                niche_rejected_in_run is not None
                and effective_niche_reject > 0
                and accepted_in_run == 0
            ) or (
                bad_runs >= self.cfg.consecutive_bad_runs_to_prune
                or stale_days >= self.cfg.stale_days_to_prune
            ):
                new_status = KolStatus.INACTIVE
                note = "pruned_inactive_or_low_quality"
            elif accepted_in_run > 0 and consistent_quality:
                new_status = KolStatus.TRUSTED
                note = "recovered_to_trusted"

        return (
            new_status,
            trust_score,
            total_accepted,
            total_rejected,
            bad_runs,
            newest_vid_ts,
            note,
        )

    def evaluate_after_scan(
        self,
        kol: KolRecord,
        *,
        accepted_in_run: int,
        rejected_in_run: int,
        latest_video_time: int,
        avg_accepted_score: float = 0.0,
        niche_rejected_in_run: int | None = None,
        credibility_tier: str = "",
        now_ts: int | None = None,
    ) -> KolRecord:
        """Update KOL trust score and status after scanning its latest posts."""
        ts = now_ts if now_ts is not None else int(time.time())
        (
            new_status,
            trust_score,
            total_accepted,
            total_rejected,
            bad_runs,
            newest_vid_ts,
            note,
        ) = self.project_after_scan(
            kol,
            accepted_in_run=accepted_in_run,
            rejected_in_run=rejected_in_run,
            latest_video_time=latest_video_time,
            avg_accepted_score=avg_accepted_score,
            niche_rejected_in_run=niche_rejected_in_run,
            credibility_tier=credibility_tier,
            now_ts=ts,
        )

        self.repo.update_kol_metrics(
            kol.sec_uid,
            status=new_status,
            trust_score=trust_score,
            accepted_count=total_accepted,
            rejected_count=total_rejected,
            consecutive_bad_runs=bad_runs,
            last_video_time=newest_vid_ts,
            last_checked_at=ts,
            note=note,
        )
        updated = self.repo.get_kol(kol.sec_uid)
        assert updated is not None
        return updated

    def prune_stale_kols(self, now_ts: int | None = None) -> dict[str, int]:
        """Sweep all active KOLs and downgrade/prune ones inactive for too long."""
        ts = now_ts if now_ts is not None else int(time.time())
        downgraded = 0
        pruned = 0
        active = self.repo.list_kols(
            [KolStatus.TRIAL, KolStatus.TRUSTED, KolStatus.DOWNGRADED]
        )

        for kol in active:
            ref_ts = kol.last_video_time or kol.created_at
            if ref_ts <= 0:
                continue
            stale_days = (ts - ref_ts) / 86400.0

            if stale_days >= self.cfg.stale_days_to_prune:
                self.repo.set_kol_status(
                    kol.sec_uid, KolStatus.INACTIVE, note=f"pruned_stale_{int(stale_days)}d"
                )
                pruned += 1
            elif (
                kol.status == KolStatus.TRUSTED
                and stale_days >= self.cfg.stale_days_to_downgrade
            ):
                self.repo.set_kol_status(
                    kol.sec_uid, KolStatus.DOWNGRADED, note=f"downgraded_stale_{int(stale_days)}d"
                )
                downgraded += 1

        return {"downgraded": downgraded, "pruned": pruned}

    def enforce_active_capacity(self, max_active_kols: int) -> int:
        """Keep only the top-performing active KOLs once evaluated pool exceeds `max_active_kols`."""
        if max_active_kols <= 0:
            return 0
        active = self.repo.list_kols(
            [KolStatus.TRIAL, KolStatus.TRUSTED, KolStatus.DOWNGRADED]
        )
        excess = len(active) - max_active_kols
        if excess <= 0:
            return 0

        # Give brand-new TRIAL KOLs a fair scan before comparing them against established channels.
        evaluated = [
            k for k in active if k.last_checked_at > 0 or k.status == KolStatus.DOWNGRADED
        ]
        tier_rank = {KolStatus.DOWNGRADED: 0, KolStatus.TRIAL: 1, KolStatus.TRUSTED: 2}
        evaluated.sort(
            key=lambda k: (
                tier_rank.get(k.status, 1),
                k.trust_score,
                k.accepted_count - k.rejected_count,
                k.accepted_count,
                k.last_video_time,
            )
        )

        pruned = 0
        for kol in evaluated[:excess]:
            if self.repo.set_kol_status(
                kol.sec_uid, KolStatus.INACTIVE, note="pruned_capacity_low_rank"
            ):
                pruned += 1
        return pruned

    def evaluate_keywords(
        self,
        config_path: Path,
        configured_keywords: list[str],
    ) -> dict[str, list[dict]]:
        """Promote winning keywords and remove failing ones above `min_discovery_keywords`."""
        active_kws = [kw for kw in configured_keywords if kw]
        stats = {
            row["keyword"]: row
            for row in self.repo.get_keyword_stats(active_kws)
            if row["active_in_config"]
        }

        promoted: list[dict] = []
        weak_candidates: list[tuple[tuple, str, str]] = []

        for kw in active_kws:
            s = stats[kw]
            if s["trusted_kols"] >= 1 and s["total_accepted"] >= 2:
                if s["status"] != "TRUSTED":
                    self.repo.set_keyword_status(kw, "TRUSTED")
                    promoted.append({"keyword": kw, "trusted_kols": s["trusted_kols"]})
                continue

            if s["search_count"] < self.cfg.keyword_min_searches and s["ban_count"] < 2:
                continue

            # Wait until discovered KOLs from this keyword have been scanned before judging.
            all_kols_evaluated = s["total_kols"] == 0 or s["evaluated_kols"] >= s["total_kols"]
            if not all_kols_evaluated:
                continue

            no_active_kols = s["trusted_kols"] == 0 and s["trial_kols"] == 0
            reason = ""
            if no_active_kols and s["ban_count"] >= 2:
                reason = "repeated_manual_bans"
            elif no_active_kols and s["consecutive_empty_runs"] >= self.cfg.keyword_max_consecutive_empty:
                reason = "no_new_kols"
            elif no_active_kols and s["total_kols"] >= 2 and s["search_count"] >= self.cfg.keyword_min_searches:
                reason = "discovered_kols_failed"

            if reason:
                weak_score = (
                    s["trusted_kols"],
                    s["quality_points"],
                    s["total_accepted"] - s["total_rejected"],
                    -s["ban_count"],
                )
                weak_candidates.append((weak_score, kw, reason))

        # Also enforce max_discovery_keywords cap if list grew past ceiling.
        min_floor = max(1, self.cfg.min_discovery_keywords)
        max_cap = max(min_floor, self.cfg.max_discovery_keywords)
        remaining_count = len(active_kws)
        removed: list[dict] = []

        weak_candidates.sort(key=lambda item: item[0])
        for _, kw, reason in weak_candidates:
            if remaining_count <= min_floor:
                break
            changed, _ = update_keyword(config_path, "discovery", kw, action="remove")
            self.repo.set_keyword_status(kw, "INACTIVE", reason=reason)
            if changed:
                remaining_count -= 1
                removed.append({"keyword": kw, "reason": reason})

        if remaining_count > max_cap:
            already_removed = {r["keyword"] for r in removed}
            evaluated_overflow = [
                (
                    (
                        stats[kw]["trusted_kols"],
                        stats[kw]["total_accepted"] - stats[kw]["total_rejected"],
                        stats[kw]["total_new_kols"],
                    ),
                    kw,
                )
                for kw in active_kws
                if kw not in already_removed and stats[kw]["search_count"] >= self.cfg.keyword_min_searches
            ]
            evaluated_overflow.sort(key=lambda x: x[0])
            for _, kw in evaluated_overflow:
                if remaining_count <= max_cap or remaining_count <= min_floor:
                    break
                changed, _ = update_keyword(config_path, "discovery", kw, action="remove")
                self.repo.set_keyword_status(kw, "INACTIVE", reason="keyword_capacity_low_rank")
                if changed:
                    remaining_count -= 1
                    removed.append({"keyword": kw, "reason": "keyword_capacity_low_rank"})

        return {"promoted": promoted, "removed": removed}

    def penalize_chinese_text(
        self,
        sec_uid: str,
        *,
        penalty: float | None = None,
        revert_accepted: int = 0,
        count_rejection: bool = True,
        now_ts: int | None = None,
    ) -> KolRecord | None:
        """Deduct KOL trust when a downloaded video contains burned-in Chinese text."""
        kol = self.repo.get_kol(sec_uid)
        if kol is None or kol.status == KolStatus.INACTIVE:
            return kol

        ts = now_ts if now_ts is not None else int(time.time())
        eff_penalty = float(
            self.cfg.chinese_text_trust_penalty if penalty is None else penalty
        )
        # Revert the provisional +8.0 video credit granted during Phase 1 metadata scan.
        revert_credit = 8.0 * max(0, revert_accepted)
        total_accepted = max(0, kol.accepted_count - max(0, revert_accepted))
        total_rejected = kol.rejected_count + (1 if count_rejection else 0)
        trust_score = max(0.0, kol.trust_score - revert_credit - max(0.0, eff_penalty))
        bad_runs = kol.consecutive_bad_runs + 1

        new_status = kol.status
        note = "chinese_text_overlay"

        if kol.status == KolStatus.TRUSTED:
            if (
                trust_score < 45.0
                or bad_runs >= self.cfg.consecutive_bad_runs_to_downgrade
                or (
                    revert_accepted > 0
                    and total_accepted < self.cfg.trial_promote_min_accepted
                )
            ):
                new_status = KolStatus.DOWNGRADED
                note = "downgraded_chinese_text"
        elif kol.status == KolStatus.DOWNGRADED:
            if bad_runs >= self.cfg.consecutive_bad_runs_to_prune or trust_score <= 20.0:
                new_status = KolStatus.INACTIVE
                note = "pruned_chinese_text"
        elif kol.status == KolStatus.TRIAL:
            if (
                bad_runs >= self.cfg.consecutive_bad_runs_to_prune
                or trust_score <= 20.0
                or (total_rejected >= self.cfg.trial_max_rejected and total_accepted == 0)
            ):
                new_status = KolStatus.INACTIVE
                note = "pruned_chinese_text"

        self.repo.update_kol_metrics(
            kol.sec_uid,
            status=new_status,
            trust_score=trust_score,
            accepted_count=total_accepted,
            rejected_count=total_rejected,
            consecutive_bad_runs=bad_runs,
            last_video_time=kol.last_video_time,
            last_checked_at=kol.last_checked_at or ts,
            note=note,
        )
        return self.repo.get_kol(sec_uid)
