"""End-to-end orchestration pipeline for Agent 1 (Douyin Fashion Scout)."""

from __future__ import annotations

from collections import Counter
from contextlib import nullcontext
from datetime import datetime
import inspect
import random
import time
from pathlib import Path
from typing import Any, Protocol

from src.agent1_scout.browser_extractor import CaptchaRequiredError
from src.agent1_scout.chinese_text_detector import (
    ChineseTextCheckResult,
    ChineseTextDetector,
)
from src.agent1_scout.downloader import download_video_assets
from src.agent1_scout.filters import evaluate_hard_filters
from src.agent1_scout.kol_manager import KolManager
from src.agent1_scout.models import (
    DownloadResult,
    KolRecord,
    KolStatus,
    VideoCandidate,
    VideoMetadata,
    VideoStatus,
)
from src.agent1_scout.repository import ScoutRepository
from src.agent1_scout.scorer import score_fashion_video
from src.common.config import ScoutConfig


class DouyinExtractorProtocol(Protocol):
    def extract_video(
        self, raw_input: str
    ) -> tuple[VideoMetadata, dict[str, str], str]: ...

    def extract_kol_posts(
        self,
        raw_input: str,
        max_videos: int = 20,
        fallback_detail_limit: int = 5,
    ) -> tuple[str, str, str, list[VideoCandidate], dict[str, str], str]: ...

    def search_fashion_posts(
        self, keyword: str, max_videos: int = 20
    ) -> tuple[list[VideoCandidate], dict[str, str], str]: ...


class ScoutPipeline:
    """Coordinates KOL scanning, video filtering/scoring, downloading, and KOL curation."""

    def __init__(
        self,
        cfg: ScoutConfig,
        repo: ScoutRepository,
        extractor: DouyinExtractorProtocol,
        *,
        config_path: Path | None = None,
        text_detector: Any | None = None,
    ) -> None:
        self.cfg = cfg
        self.repo = repo
        self.extractor = extractor
        self.config_path = config_path
        self._text_detector = text_detector
        self.kol_manager = KolManager(repo, cfg.kol_lifecycle)

    def _check_chinese_text(self, video_path: Path) -> ChineseTextCheckResult:
        if not self.cfg.video_filter.reject_chinese_text:
            return ChineseTextCheckResult(has_chinese_text=False)
        if self._text_detector is None:
            self._text_detector = ChineseTextDetector(
                sample_frames=self.cfg.video_filter.chinese_text_sample_frames,
                min_chars=self.cfg.video_filter.chinese_text_min_chars,
                min_frames=self.cfg.video_filter.chinese_text_min_frames,
                min_confidence=self.cfg.video_filter.chinese_text_min_confidence,
            )
        return self._text_detector.inspect_video(video_path)

    def _inspect_and_commit_download(
        self,
        meta: VideoMetadata,
        res: DownloadResult,
        *,
        score: float,
        kol_sec_uid: str = "",
        apply_kol_penalty: bool = False,
        revert_accepted_on_text_reject: bool = False,
        update_boost_if_trusted: bool = False,
        now_ts: int | None = None,
    ) -> tuple[bool, str, KolRecord | None]:
        """Run post-download sha256 + Chinese-text gates, persist DB status, and penalize KOL on text rejection."""
        ts = now_ts if now_ts is not None else int(time.time())
        dup_id = self.repo.get_by_sha256(res.sha256, exclude_aweme_id=meta.aweme_id)
        if dup_id is not None:
            if not res.skipped_existing:
                res.video_path.unlink(missing_ok=True)
            self.repo.record_video(
                meta,
                status=VideoStatus.REJECTED,
                score=score,
                reject_reason=f"duplicate_sha256:{dup_id}",
                now_ts=ts,
            )
            return False, "duplicate_sha256", None

        text_check = self._check_chinese_text(res.video_path)
        if text_check.has_chinese_text:
            res.video_path.unlink(missing_ok=True)
            snippet = ", ".join(text_check.sample_texts[:2])
            reason = f"chinese_text_overlay:{snippet}" if snippet else "chinese_text_overlay"
            self.repo.record_video(
                meta,
                status=VideoStatus.REJECTED,
                score=score,
                reject_reason=reason,
                now_ts=ts,
            )
            uid = kol_sec_uid or meta.author_sec_uid
            updated_kol = None
            if apply_kol_penalty and uid:
                updated_kol = self.kol_manager.penalize_chinese_text(
                    uid,
                    revert_accepted=1 if revert_accepted_on_text_reject else 0,
                    now_ts=ts,
                )
            return False, "chinese_text_overlay", updated_kol

        self.repo.record_video(
            meta,
            status=VideoStatus.DOWNLOADED,
            score=score,
            local_path=str(res.video_path),
            sha256=res.sha256,
            now_ts=ts,
        )
        if update_boost_if_trusted and meta.desc:
            desc_low = meta.desc.lower()
            matched_clean = [
                kw for kw in self.cfg.video_filter.boost_keywords if kw.lower() in desc_low
            ]
            if matched_clean:
                self.repo.update_boost_keyword_weights(
                    matched_clean, is_good=True, now_ts=ts
                )
        return True, "", None

    def _browser_session(self) -> Any:
        session_fn = getattr(self.extractor, "session", None)
        return session_fn() if callable(session_fn) else nullcontext()

    def _sleep_jitter(self) -> None:
        lo = max(0.0, self.cfg.request_delay_min_sec)
        hi = max(lo, self.cfg.request_delay_max_sec)
        if hi > 0:
            time.sleep(random.uniform(lo, hi))

    def _download_with_seq(
        self,
        meta: VideoMetadata,
        *,
        output_dir: Path,
        cookies: dict[str, str],
        user_agent: str,
        force: bool = False,
    ) -> DownloadResult:
        now_dt = datetime.now()
        date_prefix = now_dt.strftime("%d%m%Y")
        return download_video_assets(
            metadata=meta,
            output_dir=output_dir,
            cookies=cookies,
            user_agent=user_agent,
            force=force,
            existing_path=self.repo.get_existing_video_path(meta.aweme_id),
            now_dt=now_dt,
            min_seq=self.repo.get_next_daily_seq(date_prefix),
        )

    def download_single(
        self,
        raw_input: str,
        *,
        output_dir: Path | None = None,
        force: bool = False,
        track_kol: bool = True,
    ) -> dict[str, Any]:
        """Download a single Douyin video, record it in DB, and optionally seed its KOL."""
        run_id = self.repo.start_run("single_download")
        try:
            meta, cookies, user_agent = self.extractor.extract_video(raw_input)
            score = score_fashion_video(
                meta, self.cfg.video_filter, scoring_cfg=self.cfg.scoring
            )
            result: DownloadResult = self._download_with_seq(
                meta,
                output_dir=output_dir or self.cfg.raw_dir,
                cookies=cookies,
                user_agent=user_agent,
                force=force,
            )
            kept, reject_key, _ = self._inspect_and_commit_download(
                meta,
                result,
                score=score,
                kol_sec_uid=meta.author_sec_uid,
                apply_kol_penalty=bool(meta.author_sec_uid),
            )
            if not kept:
                self.repo.finish_run(run_id, videos_seen=1, videos_rejected=1)
                payload = result.to_dict()
                payload["score"] = score
                payload["rejected_reason"] = reject_key
                if reject_key == "duplicate_sha256":
                    dup_aweme_id = self.repo.get_by_sha256(
                        result.sha256, exclude_aweme_id=meta.aweme_id
                    )
                    payload["duplicate_of"] = dup_aweme_id
                return payload

            kol_action = "skipped"
            if track_kol and meta.author_sec_uid:
                _, kol_action = self.kol_manager.register_candidate(
                    sec_uid=meta.author_sec_uid,
                    nickname=meta.author_name,
                    niche=self.cfg.niche,
                    source="video_seed",
                )

            self.repo.finish_run(
                run_id,
                videos_seen=1,
                videos_downloaded=0 if result.skipped_existing else 1,
            )
            payload = result.to_dict()
            payload["score"] = score
            payload["kol_seed_status"] = kol_action
            return payload
        except Exception as exc:
            self.repo.finish_run(run_id, error_message=str(exc))
            raise

    def add_kol(
        self,
        raw_input: str,
        *,
        trusted: bool = False,
        reactivate: bool = True,
    ) -> tuple[KolRecord, str]:
        """Resolve a KOL profile URL, sec_uid, or sample video URL and save to DB."""
        if "/video/" in raw_input or "/note/" in raw_input:
            meta, _, _ = self.extractor.extract_video(raw_input)
            sec_uid = meta.author_sec_uid
            nickname = meta.author_name
            profile_url = f"https://www.douyin.com/user/{sec_uid}" if sec_uid else ""
            candidates = [VideoCandidate(meta)] if meta.aweme_id else []
        else:
            sec_uid, nickname, profile_url, candidates, _, _ = (
                self.extractor.extract_kol_posts(
                    raw_input, max_videos=5, fallback_detail_limit=0
                )
            )
        if not sec_uid:
            raise ValueError(f"Could not determine sec_uid from {raw_input!r}")

        record, action = self.kol_manager.register_candidate(
            sec_uid=sec_uid,
            nickname=nickname,
            profile_url=profile_url,
            niche=self.cfg.niche,
            source="manual",
            trusted=trusted,
            reactivate=reactivate,
        )
        assert record is not None
        if candidates:
            latest_ts = max((c.metadata.create_time for c in candidates), default=0)
            if latest_ts > record.last_video_time:
                self.repo.update_kol_metrics(
                    record.sec_uid,
                    status=record.status,
                    trust_score=record.trust_score,
                    accepted_count=record.accepted_count,
                    rejected_count=record.rejected_count,
                    consecutive_bad_runs=record.consecutive_bad_runs,
                    last_video_time=latest_ts,
                    last_checked_at=record.last_checked_at,
                )
                refreshed = self.repo.get_kol(record.sec_uid)
                assert refreshed is not None
                record = refreshed
        return record, action

    def scan_kols(
        self,
        *,
        limit_kols: int = 5,
        max_downloads: int | None = None,
        ignore_cooldown: bool = False,
        dry_run: bool = False,
        collect_only: bool = False,
        exclude_sec_uids: set[str] | None = None,
        _collect_bucket: list[dict[str, Any]] | None = None,
        _session_pool: list[dict[str, Any]] | None = None,
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        """Scan due KOLs, filter/score unseen videos, download Top N, and update KOL status."""
        ts = now_ts if now_ts is not None else int(time.time())
        download_cap = (
            max_downloads
            if max_downloads is not None
            else self.cfg.scoring.max_downloads_per_run
        )
        run_id = self.repo.start_run("kol_scan", now_ts=ts)
        excluded = tuple(sorted(exclude_sec_uids or ()))

        norm_cd = 0 if ignore_cooldown else self.cfg.kol_lifecycle.kol_scan_cooldown_hours * 3600
        down_cd = 0 if ignore_cooldown else self.cfg.kol_lifecycle.downgraded_scan_cooldown_hours * 3600
        if limit_kols >= 2:
            trusted_slots = max(1, limit_kols // 3)
            due_trusted = self.repo.get_due_kols(
                limit=trusted_slots,
                normal_cooldown_sec=norm_cd,
                downgraded_cooldown_sec=down_cd,
                statuses=[KolStatus.TRUSTED],
                exclude_sec_uids=excluded,
                now_ts=ts,
            )
            remaining_slots = limit_kols - len(due_trusted)
            due_other = self.repo.get_due_kols(
                limit=remaining_slots,
                normal_cooldown_sec=norm_cd,
                downgraded_cooldown_sec=down_cd,
                statuses=[KolStatus.TRIAL, KolStatus.DOWNGRADED],
                exclude_sec_uids=excluded,
                now_ts=ts,
            )
            due_kols = due_trusted + due_other
            if len(due_kols) < limit_kols:
                seen_uids = {k.sec_uid for k in due_kols} | set(excluded)
                extra_trusted = [
                    k
                    for k in self.repo.get_due_kols(
                        limit=limit_kols,
                        normal_cooldown_sec=norm_cd,
                        downgraded_cooldown_sec=down_cd,
                        statuses=[KolStatus.TRUSTED],
                        exclude_sec_uids=tuple(sorted(seen_uids)),
                        now_ts=ts,
                    )
                    if k.sec_uid not in seen_uids
                ]
                due_kols.extend(extra_trusted[: limit_kols - len(due_kols)])
        else:
            due_kols = self.repo.get_due_kols(
                limit=limit_kols,
                normal_cooldown_sec=norm_cd,
                downgraded_cooldown_sec=down_cd,
                exclude_sec_uids=excluded,
                now_ts=ts,
            )

        next_due_in_sec = 0
        if not due_kols:
            next_due_in_sec = self.repo.get_seconds_until_next_due(
                normal_cooldown_sec=self.cfg.kol_lifecycle.kol_scan_cooldown_hours * 3600,
                downgraded_cooldown_sec=self.cfg.kol_lifecycle.downgraded_scan_cooldown_hours * 3600,
                now_ts=ts,
            )

        total_seen = 0
        total_already_seen = 0
        total_passing = 0
        total_rejected = 0
        downloaded_items: list[dict[str, Any]] = []
        rejected_samples: list[dict[str, Any]] = []
        kol_summaries: list[dict[str, Any]] = []
        kol_errors: list[dict[str, str]] = []
        reject_counts: Counter[str] = Counter()
        remaining_budget = download_cap
        keyword_weights = self.repo.get_boost_keyword_weights()

        try:
            with self._browser_session():
                for idx, kol in enumerate(due_kols):
                    if idx > 0:
                        self._sleep_jitter()

                    try:
                        _, nickname, _, candidates, cookies, user_agent = (
                            self.extractor.extract_kol_posts(
                                kol.profile_url or kol.sec_uid, max_videos=20
                            )
                        )
                    except CaptchaRequiredError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        kol_errors.append(
                            {
                                "sec_uid": kol.sec_uid,
                                "nickname": kol.nickname,
                                "error": str(exc),
                            }
                        )
                        continue

                    if nickname and nickname != kol.nickname:
                        self.repo.upsert_kol(kol.sec_uid, nickname=nickname, now_ts=ts)

                    profile_meta = getattr(self.extractor, "last_profile_meta", None) or {}
                    follower_count = int(profile_meta.get("follower_count", 0) or 0)
                    if (kol.last_checked_at == 0 or not kol.credibility_tier) and candidates:
                        cred = self.kol_manager.assess_initial_credibility(
                            candidates,
                            self.cfg.video_filter,
                            follower_count=follower_count,
                            now_ts=ts,
                        )
                        self.repo.update_kol_credibility(
                            kol.sec_uid,
                            initial_credibility=cred.score,
                            credibility_tier=cred.tier,
                            follower_count=cred.follower_count,
                        )
                        kol.initial_credibility = cred.score
                        kol.credibility_tier = cred.tier
                        if cred.follower_count > 0:
                            kol.follower_count = cred.follower_count
                        if (
                            kol.status == KolStatus.TRIAL
                            and kol.last_checked_at == 0
                            and cred.tier == "HIGH"
                        ):
                            kol.trust_score = max(kol.trust_score, min(75.0, cred.score))

                    latest_video_time = max(
                        (c.metadata.create_time for c in candidates), default=0
                    )
                    is_trusted = kol.status == KolStatus.TRUSTED
                    trusted_bypass = is_trusted and self.cfg.kol_lifecycle.trusted_bypass_engagement
                    passing: list[VideoCandidate] = []
                    soft_clean_pool: list[VideoCandidate] = []
                    rejected_in_run = 0
                    niche_rejected_in_run = 0

                    for cand in candidates:
                        meta = cand.metadata
                        if not meta.aweme_id:
                            continue
                        total_seen += 1
                        if self.repo.has_video(meta.aweme_id):
                            total_already_seen += 1
                            continue

                        filt = evaluate_hard_filters(
                            cand,
                            self.cfg.video_filter,
                            trusted_kol=trusted_bypass,
                            check_boost_keyword=False,
                        )
                        if not filt.passed:
                            rejected_in_run += 1
                            total_rejected += 1
                            if filt.reason.startswith("reject_keyword:"):
                                niche_rejected_in_run += 1
                            reason_key = filt.reason.split(" ", 1)[0].split(":", 1)[0]
                            reject_counts[reason_key] += 1
                            cand_score = score_fashion_video(
                                meta,
                                self.cfg.video_filter,
                                now_ts=ts,
                                keyword_weights=keyword_weights,
                                scoring_cfg=self.cfg.scoring,
                            )
                            if (
                                _session_pool is not None
                                and reason_key in {"low_likes", "low_collects", "no_fashion_keyword"}
                                and evaluate_hard_filters(cand, self.cfg.video_filter, trusted_kol=True).passed
                            ):
                                cand.score = cand_score
                                soft_clean_pool.append(cand)
                            rejected_samples.append(
                                {
                                    "aweme_id": meta.aweme_id,
                                    "kol_sec_uid": meta.author_sec_uid,
                                    "author_name": meta.author_name,
                                    "desc": meta.desc,
                                    "digg_count": meta.digg_count,
                                    "collect_count": meta.collect_count,
                                    "score": cand_score,
                                    "reject_reason": filt.reason,
                                }
                            )
                            self.repo.record_video(
                                meta,
                                status=VideoStatus.REJECTED,
                                score=cand_score,
                                reject_reason=filt.reason,
                                now_ts=ts,
                            )
                            continue

                        cand.score = score_fashion_video(
                            meta,
                            self.cfg.video_filter,
                            now_ts=ts,
                            keyword_weights=keyword_weights,
                            scoring_cfg=self.cfg.scoring,
                        )
                        if not trusted_bypass and cand.score < self.cfg.scoring.min_video_score:
                            rejected_in_run += 1
                            total_rejected += 1
                            reject_counts["low_score"] += 1
                            if _session_pool is not None:
                                soft_clean_pool.append(cand)
                            rejected_samples.append(
                                {
                                    "aweme_id": meta.aweme_id,
                                    "kol_sec_uid": meta.author_sec_uid,
                                    "author_name": meta.author_name,
                                    "desc": meta.desc,
                                    "digg_count": meta.digg_count,
                                    "collect_count": meta.collect_count,
                                    "score": cand.score,
                                    "reject_reason": f"low_score ({cand.score})",
                                }
                            )
                            self.repo.record_video(
                                meta,
                                status=VideoStatus.REJECTED,
                                score=cand.score,
                                reject_reason=f"low_score ({cand.score})",
                                now_ts=ts,
                            )
                            continue

                        passing.append(cand)

                    passing.sort(key=lambda c: c.score, reverse=True)
                    if is_trusted:
                        kol_cap = self.cfg.scoring.max_downloads_per_trusted_kol + (
                            1 if kol.trust_score >= 85.0 else 0
                        )
                    elif (
                        kol.credibility_tier == "HIGH"
                        and self.cfg.scoring.max_downloads_per_kol >= 2
                    ):
                        kol_cap = min(
                            self.cfg.scoring.max_downloads_per_trusted_kol,
                            self.cfg.scoring.max_downloads_per_kol + 1,
                        )
                    else:
                        kol_cap = self.cfg.scoring.max_downloads_per_kol
                    per_kol_cap = min(kol_cap, remaining_budget)
                    selected = passing[:per_kol_cap] if per_kol_cap > 0 else []

                    accepted_in_run = 0
                    chinese_text_hits = 0
                    avg_score = (
                        sum(c.score for c in passing) / len(passing) if passing else 0.0
                    )
                    projected_status, *_ = self.kol_manager.project_after_scan(
                        kol,
                        accepted_in_run=len(passing),
                        rejected_in_run=rejected_in_run,
                        latest_video_time=latest_video_time,
                        avg_accepted_score=avg_score,
                        niche_rejected_in_run=niche_rejected_in_run,
                        credibility_tier=kol.credibility_tier,
                        now_ts=ts,
                    )
                    if projected_status == KolStatus.INACTIVE and not dry_run:
                        # Do not pollute data/1_raw with accidental hits from a KOL that just failed evaluation.
                        for cand in passing:
                            rejected_in_run += 1
                            total_rejected += 1
                            self.repo.record_video(
                                cand.metadata,
                                status=VideoStatus.REJECTED,
                                score=cand.score,
                                reject_reason="kol_failed_trial",
                                now_ts=ts,
                            )
                    elif dry_run or collect_only:
                        accepted_in_run = len(passing)
                        total_passing += accepted_in_run
                        if collect_only and _collect_bucket is not None:
                            for cand in passing:
                                _collect_bucket.append(
                                    {
                                        "candidate": cand,
                                        "tier": 0,
                                        "score": cand.score,
                                        "cookies": cookies,
                                        "user_agent": user_agent,
                                        "sec_uid": kol.sec_uid,
                                        "kol_cap": kol_cap,
                                        "kol_status_after": projected_status,
                                    }
                                )
                    else:
                        accepted_in_run = len(passing)
                        total_passing += accepted_in_run
                        chinese_text_hits = 0
                        for cand in selected:
                            res = self._download_with_seq(
                                cand.metadata,
                                output_dir=self.cfg.raw_dir,
                                cookies=cookies,
                                user_agent=user_agent,
                            )
                            kept, reject_key, _ = self._inspect_and_commit_download(
                                cand.metadata,
                                res,
                                score=cand.score,
                                kol_sec_uid=kol.sec_uid,
                                apply_kol_penalty=False,
                                update_boost_if_trusted=False,
                                now_ts=ts,
                            )
                            if not kept:
                                rejected_in_run += 1
                                total_rejected += 1
                                accepted_in_run = max(0, accepted_in_run - 1)
                                total_passing = max(0, total_passing - 1)
                                reject_counts[reject_key] += 1
                                if reject_key == "chinese_text_overlay":
                                    chinese_text_hits += 1
                                continue

                            if projected_status == KolStatus.TRUSTED and cand.metadata.desc:
                                desc_low = cand.metadata.desc.lower()
                                matched_clean = [
                                    kw
                                    for kw in self.cfg.video_filter.boost_keywords
                                    if kw.lower() in desc_low
                                ]
                                if matched_clean:
                                    keyword_weights.update(
                                        self.repo.update_boost_keyword_weights(
                                            matched_clean, is_good=True, now_ts=ts
                                        )
                                    )
                            item = res.to_dict()
                            item["score"] = cand.score
                            downloaded_items.append(item)
                            remaining_budget -= 1

                    if _session_pool is not None and projected_status != KolStatus.INACTIVE and not dry_run:
                        selected_ids = set() if collect_only else {c.metadata.aweme_id for c in selected}
                        if not collect_only:
                            for extra_pass in passing:
                                if extra_pass.metadata.aweme_id not in selected_ids:
                                    _session_pool.append(
                                        {
                                            "candidate": extra_pass,
                                            "tier": 1,
                                            "score": extra_pass.score,
                                            "cookies": cookies,
                                            "user_agent": user_agent,
                                            "sec_uid": kol.sec_uid,
                                        }
                                    )
                        for soft_cand in soft_clean_pool:
                            _session_pool.append(
                                {
                                    "candidate": soft_cand,
                                    "tier": 2,
                                    "score": soft_cand.score,
                                    "cookies": cookies,
                                    "user_agent": user_agent,
                                    "sec_uid": kol.sec_uid,
                                }
                            )

                    avg_score = (
                        sum(c.score for c in passing) / len(passing) if passing else 0.0
                    )
                    updated_kol = self.kol_manager.evaluate_after_scan(
                        kol,
                        accepted_in_run=accepted_in_run,
                        rejected_in_run=rejected_in_run,
                        latest_video_time=latest_video_time,
                        avg_accepted_score=avg_score,
                        niche_rejected_in_run=niche_rejected_in_run,
                        credibility_tier=kol.credibility_tier,
                        now_ts=ts,
                    )
                    if not dry_run and not collect_only:
                        for _ in range(chinese_text_hits):
                            penalized = self.kol_manager.penalize_chinese_text(
                                kol.sec_uid,
                                count_rejection=False,
                                now_ts=ts,
                            )
                            if penalized is not None:
                                updated_kol = penalized
                    kol_summaries.append(
                        {
                            "sec_uid": updated_kol.sec_uid,
                            "nickname": updated_kol.nickname,
                            "old_status": kol.status,
                            "new_status": updated_kol.status,
                            "trust_score": updated_kol.trust_score,
                            "credibility_tier": updated_kol.credibility_tier,
                            "initial_credibility": updated_kol.initial_credibility,
                            "follower_count": updated_kol.follower_count,
                            "passing": accepted_in_run,
                            "rejected": rejected_in_run,
                        }
                    )

            rejected_samples.sort(key=lambda x: x["digg_count"], reverse=True)
            err_msg = "; ".join(f"{e['sec_uid']}: {e['error']}" for e in kol_errors)
            self.repo.finish_run(
                run_id,
                kols_checked=len(kol_summaries),
                videos_seen=total_seen,
                videos_downloaded=len(downloaded_items),
                videos_rejected=total_rejected,
                error_message=err_msg,
                now_ts=ts,
            )
            return {
                "run_id": run_id,
                "kols_checked": len(kol_summaries),
                "videos_seen": total_seen,
                "videos_already_seen": total_already_seen,
                "videos_passing": total_passing,
                "videos_rejected": total_rejected,
                "videos_downloaded": len(downloaded_items),
                "top_fill_count": 0,
                "downloaded": downloaded_items,
                "top_rejected_samples": rejected_samples[:5],
                "kol_updates": kol_summaries,
                "reject_summary": dict(reject_counts),
                "errors": kol_errors,
                "next_due_in_sec": next_due_in_sec,
            }
        except Exception as exc:
            self.repo.finish_run(
                run_id,
                kols_checked=len(kol_summaries),
                videos_seen=total_seen,
                videos_downloaded=len(downloaded_items),
                videos_rejected=total_rejected,
                error_message=str(exc),
                now_ts=ts,
            )
            raise

    def _search_keyword_posts(
        self,
        keyword: str,
        *,
        max_videos: int,
        known_sec_uids: set[str],
    ) -> tuple[list[VideoCandidate], dict[str, str], str]:
        search_fn: Any = self.extractor.search_fashion_posts
        sig = inspect.signature(search_fn)
        if "max_scrolls" in sig.parameters:
            kwargs: dict[str, Any] = {
                "max_videos": max_videos,
                "max_scrolls": self.cfg.kol_lifecycle.discover_max_scrolls,
                "known_sec_uids": known_sec_uids,
                "target_new_kols": self.cfg.kol_lifecycle.discover_target_new_kols,
            }
            if "candidate_filter" in sig.parameters:
                kwargs["candidate_filter"] = (
                    lambda cand: evaluate_hard_filters(cand, self.cfg.video_filter).passed
                    and score_fashion_video(
                        cand.metadata,
                        self.cfg.video_filter,
                        scoring_cfg=self.cfg.scoring,
                    )
                    >= self.cfg.scoring.min_video_score
                )
            return search_fn(keyword, **kwargs)
        return self.extractor.search_fashion_posts(keyword, max_videos=max_videos)

    def discover_kols(
        self,
        keywords: list[str] | None = None,
        *,
        max_per_keyword: int = 40,
        select_optimal: bool = False,
        limit_keywords: int | None = None,
        _session_pool: list[dict[str, Any]] | None = None,
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        """Search fashion keywords and add promising authors as TRIAL KOLs."""
        ts = now_ts if now_ts is not None else int(time.time())
        if keywords is not None:
            target_keywords = keywords
        elif select_optimal:
            target_keywords = self.repo.select_optimal_keywords(
                self.cfg.discovery_keywords,
                limit=limit_keywords or self.cfg.kol_lifecycle.keywords_per_run,
                now_ts=ts,
            )
        else:
            target_keywords = list(self.cfg.discovery_keywords)

        run_id = self.repo.start_run("search_discover", now_ts=ts)

        total_seen = 0
        total_passing = 0
        total_rejected = 0
        discovered: list[dict[str, Any]] = []
        ignored_inactive: list[str] = []
        keyword_errors: list[dict[str, str]] = []
        known_uids = self.repo.list_all_kol_sec_uids()

        try:
            with self._browser_session():
                for idx, kw in enumerate(target_keywords):
                    if idx > 0:
                        self._sleep_jitter()

                    try:
                        candidates, disc_cookies, disc_ua = self._search_keyword_posts(
                            kw,
                            max_videos=max_per_keyword,
                            known_sec_uids=known_uids,
                        )
                    except CaptchaRequiredError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        keyword_errors.append({"keyword": kw, "error": str(exc)})
                        continue

                    new_for_kw = 0
                    for cand in candidates:
                        meta = cand.metadata
                        total_seen += 1
                        desc_l = meta.desc.lower()
                        wall_kws = [
                            kw.lower()
                            for kw in (
                                self.cfg.video_filter.niche_keywords
                                + self.cfg.video_filter.boost_keywords
                            )
                        ]
                        niche_ok = (not self.cfg.video_filter.niche_keywords) or any(
                            kw in desc_l for kw in wall_kws
                        )
                        if (
                            _session_pool is not None
                            and meta.aweme_id
                            and niche_ok
                            and evaluate_hard_filters(cand, self.cfg.video_filter, trusted_kol=True).passed
                        ):
                            existing_kol = (
                                self.repo.get_kol(meta.author_sec_uid)
                                if meta.author_sec_uid
                                else None
                            )
                            if existing_kol is None or existing_kol.status != KolStatus.INACTIVE:
                                _session_pool.append(
                                    {
                                        "candidate": cand,
                                        "tier": 3,
                                        "score": score_fashion_video(
                                            meta,
                                            self.cfg.video_filter,
                                            now_ts=ts,
                                            scoring_cfg=self.cfg.scoring,
                                        ),
                                        "cookies": disc_cookies,
                                        "user_agent": disc_ua,
                                        "sec_uid": meta.author_sec_uid,
                                    }
                                )
                        filt = evaluate_hard_filters(cand, self.cfg.video_filter)
                        if not filt.passed:
                            total_rejected += 1
                            continue
                        score = score_fashion_video(
                            meta,
                            self.cfg.video_filter,
                            now_ts=ts,
                            scoring_cfg=self.cfg.scoring,
                        )
                        if score < self.cfg.scoring.min_video_score:
                            total_rejected += 1
                            continue
                        if not meta.author_sec_uid:
                            continue

                        total_passing += 1
                        record, action = self.kol_manager.register_candidate(
                            sec_uid=meta.author_sec_uid,
                            nickname=meta.author_name,
                            niche=self.cfg.niche,
                            source=f"search:{kw}",
                            now_ts=ts,
                        )
                        known_uids.add(meta.author_sec_uid)
                        if action == "created" and record is not None:
                            new_for_kw += 1
                            discovered.append(
                                {
                                    "sec_uid": record.sec_uid,
                                    "nickname": record.nickname,
                                    "keyword": kw,
                                    "sample_video": meta.aweme_id,
                                    "sample_score": score,
                                }
                            )
                        elif action == "ignored_inactive":
                            ignored_inactive.append(meta.author_sec_uid)

                    self.repo.record_keyword_search(
                        kw,
                        videos_seen=len(candidates),
                        new_kols_added=new_for_kw,
                        now_ts=ts,
                    )

            err_msg = "; ".join(f"{e['keyword']}: {e['error']}" for e in keyword_errors)
            self.repo.finish_run(
                run_id,
                videos_seen=total_seen,
                videos_rejected=total_rejected,
                error_message=err_msg,
                now_ts=ts,
            )
            return {
                "keywords": target_keywords,
                "videos_seen": total_seen,
                "videos_rejected": total_rejected,
                "new_kols_added": len(discovered),
                "discovered_kols": discovered,
                "ignored_inactive_count": len(set(ignored_inactive)),
                "errors": keyword_errors,
            }
        except Exception as exc:
            self.repo.finish_run(
                run_id,
                videos_seen=total_seen,
                videos_rejected=total_rejected,
                error_message=str(exc),
                now_ts=ts,
            )
            raise

    def ban_kol(
        self,
        target: str,
        *,
        reason: str = "manual_ban",
        clean_raw: bool = True,
    ) -> dict[str, Any]:
        """Permanently mark a KOL INACTIVE by sec_uid, aweme_id, file path, or nickname."""
        kol, sec_uid, nickname = self.repo.resolve_kol(target)
        if not sec_uid:
            raise ValueError(f"Khong tim thay KOL tu '{target}'.")

        trigger_row = self.repo.find_video_by_target(target)
        kol_source = kol.source if kol is not None else "manual_ban"

        if kol is None:
            self.repo.upsert_kol(
                sec_uid=sec_uid,
                nickname=nickname,
                niche=self.cfg.niche,
                status=KolStatus.INACTIVE,
                source="manual_ban",
                note=reason,
            )
            self.repo.set_kol_status(sec_uid, KolStatus.INACTIVE, note=reason, trust_score=0.0)
        else:
            self.repo.set_kol_status(sec_uid, KolStatus.INACTIVE, note=reason, trust_score=0.0)

        removed_files: list[str] = []
        removed_videos: list[dict[str, str]] = []
        if clean_raw:
            for row in self.repo.list_downloaded_videos_by_kol(sec_uid):
                local_path = row.get("local_path") or ""
                if local_path:
                    p = Path(local_path)
                    if p.exists():
                        p.unlink(missing_ok=True)
                        removed_files.append(str(p))
                        removed_videos.append(
                            {
                                "aweme_id": str(row["aweme_id"]),
                                "path": str(p),
                                "desc": str(row.get("desc") or ""),
                            }
                        )
                self.repo.mark_video_rejected(row["aweme_id"], f"kol_banned:{reason}")

        trigger_video: dict[str, Any] | None = None
        if trigger_row is not None:
            desc_text = str(trigger_row.get("desc") or "")
            desc_lower = desc_text.lower()
            matched_boost = [
                kw for kw in self.cfg.video_filter.boost_keywords if kw.lower() in desc_lower
            ]
            trigger_video = {
                "aweme_id": str(trigger_row.get("aweme_id") or ""),
                "desc": desc_text,
                "score": float(trigger_row.get("score") or 0.0),
                "digg_count": int(trigger_row.get("digg_count") or 0),
                "collect_count": int(trigger_row.get("collect_count") or 0),
                "local_path": str(trigger_row.get("local_path") or ""),
                "matched_boost_keywords": matched_boost,
            }

        penalized_boost: dict[str, float] = {}
        if trigger_video is not None and trigger_video["matched_boost_keywords"]:
            penalized_boost = self.repo.update_boost_keyword_weights(
                trigger_video["matched_boost_keywords"], is_good=False
            )

        kw_feedback = self.repo.penalize_and_reward_keywords(
            kol_source, self.cfg.discovery_keywords
        )
        rewarded_kols_count = self.repo.reward_clean_trusted_kols(
            exclude_sec_uid=sec_uid, points=3.0
        )

        return {
            "banned": True,
            "sec_uid": sec_uid,
            "nickname": nickname or (kol.nickname if kol else ""),
            "kol_source": kol_source,
            "reason": reason,
            "removed_files": removed_files,
            "removed_videos": removed_videos,
            "trigger_video": trigger_video,
            "feedback_applied": {
                "rewarded_clean_kols": rewarded_kols_count,
                "penalized_keyword": kw_feedback["penalized_keyword"],
                "rewarded_keywords": kw_feedback["rewarded_keywords"],
                "penalized_boost_keywords": penalized_boost,
            },
        }

    def pause_kol(
        self,
        target: str,
        *,
        days: int = 7,
        reason: str = "manual_pause",
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        """Temporarily pause a KOL (by sec_uid, aweme_id, file, or nickname) without banning or deleting files."""
        kol, sec_uid, nickname = self.repo.resolve_kol(target)
        if not sec_uid or kol is None:
            raise ValueError(f"Khong tim thay KOL tu '{target}'.")
        if kol.status == KolStatus.INACTIVE:
            raise ValueError(f"KOL '{nickname or sec_uid}' da bi loai vinh vien (INACTIVE), khong the tam dung.")
        updated = self.repo.pause_kol(sec_uid, days=days, reason=reason, now_ts=now_ts)
        assert updated is not None
        return {
            "paused": True,
            "sec_uid": updated.sec_uid,
            "nickname": updated.nickname,
            "resume_status": updated.resume_status,
            "days": days,
            "paused_until": updated.paused_until,
            "reason": reason,
        }

    def resume_kol(self, target: str, *, now_ts: int | None = None) -> dict[str, Any]:
        """Resume a temporarily paused KOL back to active rotation."""
        kol, sec_uid, nickname = self.repo.resolve_kol(target)
        if not sec_uid or kol is None:
            raise ValueError(f"Khong tim thay KOL tu '{target}'.")
        if kol.status != KolStatus.PAUSED:
            return {
                "resumed": False,
                "sec_uid": kol.sec_uid,
                "nickname": kol.nickname,
                "status": kol.status,
            }
        updated = self.repo.resume_kol(sec_uid, now_ts=now_ts)
        assert updated is not None
        return {
            "resumed": True,
            "sec_uid": updated.sec_uid,
            "nickname": updated.nickname,
            "status": updated.status,
        }

    def clean_off_niche(self, *, dry_run: bool = False) -> dict[str, Any]:
        """Re-evaluate all downloaded videos & active KOLs against the current config; purge off-niche items."""
        downloaded_rows = self.repo.list_all_downloaded_videos()
        removed_videos: list[dict[str, Any]] = []
        survived_by_kol: dict[str, int] = {}
        removed_by_kol: dict[str, int] = {}
        kol_files_left: dict[str, list[dict[str, Any]]] = {}

        now_ts = int(time.time())
        for row in downloaded_rows:
            uid = str(row.get("kol_sec_uid") or "")
            meta = VideoMetadata(
                aweme_id=str(row["aweme_id"]),
                desc=str(row.get("desc") or ""),
                author_name=str(row.get("author_name") or ""),
                author_sec_uid=uid,
                duration_ms=int(row.get("duration_ms") or 0),
                width=int(row.get("width") or 0),
                height=int(row.get("height") or 0),
                digg_count=int(row.get("digg_count") or 0),
                comment_count=int(row.get("comment_count") or 0),
                collect_count=int(row.get("collect_count") or 0),
                share_count=int(row.get("share_count") or 0),
                play_urls=[str(row.get("source_url") or row.get("local_path") or "downloaded")],
                cover_url=str(row.get("cover_url") or ""),
                create_time=int(row.get("create_time") or 0),
                source_url=str(row.get("source_url") or ""),
            )
            filt = evaluate_hard_filters(
                VideoCandidate(meta),
                self.cfg.video_filter,
                check_boost_keyword=False,
            )
            fail_reason = ""
            if not filt.passed:
                fail_reason = filt.reason
            else:
                new_score = score_fashion_video(
                    meta,
                    self.cfg.video_filter,
                    now_ts=now_ts,
                    scoring_cfg=self.cfg.scoring,
                )
                if new_score < self.cfg.scoring.min_video_score:
                    fail_reason = f"low_score ({new_score})"

            if fail_reason:
                removed_by_kol[uid] = removed_by_kol.get(uid, 0) + 1
                local_path = str(row.get("local_path") or "")
                removed_videos.append(
                    {
                        "aweme_id": meta.aweme_id,
                        "kol_sec_uid": uid,
                        "author_name": meta.author_name,
                        "local_path": local_path,
                        "desc": meta.desc,
                        "reason": fail_reason,
                    }
                )
                if not dry_run:
                    if local_path:
                        Path(local_path).unlink(missing_ok=True)
                    self.repo.mark_video_rejected(
                        meta.aweme_id, f"clean_off_niche:{fail_reason}"
                    )
            else:
                survived_by_kol[uid] = survived_by_kol.get(uid, 0) + 1
                kol_files_left.setdefault(uid, []).append(row)

        removed_kols: list[dict[str, Any]] = []
        for uid, dropped_cnt in removed_by_kol.items():
            if not uid:
                continue
            kol = self.repo.get_kol(uid)
            if kol is None or kol.status == KolStatus.INACTIVE:
                continue
            survived_cnt = survived_by_kol.get(uid, 0)
            total_rejected = kol.rejected_count + dropped_cnt
            if survived_cnt == 0 or (survived_cnt * 2 < total_rejected):
                extra_removed = 0
                if not dry_run:
                    self.repo.set_kol_status(
                        uid, KolStatus.INACTIVE, note="clean_off_niche_kol"
                    )
                    for left_row in kol_files_left.get(uid, []):
                        lp = str(left_row.get("local_path") or "")
                        if lp:
                            Path(lp).unlink(missing_ok=True)
                            extra_removed += 1
                        self.repo.mark_video_rejected(
                            str(left_row["aweme_id"]), "kol_banned:clean_off_niche"
                        )
                removed_kols.append(
                    {
                        "sec_uid": uid,
                        "nickname": kol.nickname,
                        "source": kol.source,
                        "survived_videos": survived_cnt,
                        "off_niche_videos": dropped_cnt,
                        "extra_files_removed": extra_removed,
                    }
                )

        remaining_raw = (
            sum(1 for p in self.cfg.raw_dir.glob("*.mp4") if p.is_file())
            if self.cfg.raw_dir.exists()
            else 0
        )
        return {
            "dry_run": dry_run,
            "videos_audited": len(downloaded_rows),
            "videos_removed_count": len(removed_videos),
            "removed_videos": removed_videos,
            "kols_removed_count": len(removed_kols),
            "removed_kols": removed_kols,
            "remaining_raw_count": remaining_raw,
        }

    def process_reject_folder(self, *, clean_raw: bool = True) -> dict[str, Any]:
        """Scan `data/0_reject_kol/` for dropped videos, ban their KOLs, and clean up."""
        reject_dir = self.cfg.reject_kol_dir
        if not reject_dir.exists():
            return {"banned_kols": [], "unmatched_files": [], "removed_files_count": 0}

        banned_kols: list[dict[str, Any]] = []
        banned_uids: set[str] = set()
        unmatched_files: list[str] = []
        removed_count = 0

        for file_path in sorted(reject_dir.iterdir()):
            if not file_path.is_file() or file_path.name == ".gitkeep":
                continue
            try:
                res = self.ban_kol(
                    file_path.name, reason="rejected_in_folder", clean_raw=clean_raw
                )
                file_path.unlink(missing_ok=True)
                removed_count += 1 + len(res["removed_files"])
                if res["sec_uid"] not in banned_uids:
                    banned_uids.add(res["sec_uid"])
                    banned_kols.append(res)
            except ValueError:
                unmatched_files.append(file_path.name)

        return {
            "banned_kols": banned_kols,
            "unmatched_files": unmatched_files,
            "removed_files_count": removed_count,
        }

    @staticmethod
    def _merge_scan_results(base: dict[str, Any], extra: dict[str, Any]) -> None:
        base["kols_checked"] += extra.get("kols_checked", 0)
        base["videos_seen"] += extra.get("videos_seen", 0)
        base["videos_already_seen"] += extra.get("videos_already_seen", 0)
        base["videos_passing"] += extra.get("videos_passing", 0)
        base["videos_rejected"] += extra.get("videos_rejected", 0)
        base["videos_downloaded"] += extra.get("videos_downloaded", 0)
        base["downloaded"].extend(extra.get("downloaded", []))
        base["kol_updates"].extend(extra.get("kol_updates", []))
        base["errors"].extend(extra.get("errors", []))
        for k, v in (extra.get("reject_summary") or {}).items():
            base["reject_summary"][k] = base["reject_summary"].get(k, 0) + v
        combined_rejected = list(base.get("top_rejected_samples") or []) + list(
            extra.get("top_rejected_samples") or []
        )
        combined_rejected.sort(key=lambda x: x.get("digg_count", 0), reverse=True)
        base["top_rejected_samples"] = combined_rejected[:5]
        if extra.get("next_due_in_sec", 0):
            base["next_due_in_sec"] = extra["next_due_in_sec"]

    @staticmethod
    def _merge_discover_results(base: dict[str, Any], extra: dict[str, Any]) -> None:
        base["keywords"].extend(extra.get("keywords", []))
        base["videos_seen"] += extra.get("videos_seen", 0)
        base["videos_rejected"] += extra.get("videos_rejected", 0)
        base["new_kols_added"] += extra.get("new_kols_added", 0)
        base["discovered_kols"].extend(extra.get("discovered_kols", []))
        base["ignored_inactive_count"] += extra.get("ignored_inactive_count", 0)
        base["errors"].extend(extra.get("errors", []))

    def _try_download_pool_entry(
        self,
        entry: dict[str, Any],
        scan_res: dict[str, Any],
        *,
        is_top_fill: bool,
        now_ts: int,
    ) -> bool:
        """Download a vetted pool candidate if not yet downloaded/duplicate-sha256; return True if kept."""
        cand: VideoCandidate = entry["candidate"]
        meta = cand.metadata
        if not meta.aweme_id or self.repo.has_downloaded(meta.aweme_id):
            return False

        uid = entry.get("sec_uid") or meta.author_sec_uid
        kol_after = entry.get("kol_status_after")
        if uid:
            kol = self.repo.get_kol(uid)
            if kol is not None:
                if kol.status == KolStatus.INACTIVE:
                    return False
                kol_after = kol.status

        res = self._download_with_seq(
            meta,
            output_dir=self.cfg.raw_dir,
            cookies=entry.get("cookies") or {},
            user_agent=entry.get("user_agent") or "",
        )
        kept, reject_key, updated_kol = self._inspect_and_commit_download(
            meta,
            res,
            score=entry["score"],
            kol_sec_uid=uid,
            apply_kol_penalty=True,
            revert_accepted_on_text_reject=True,
            update_boost_if_trusted=(kol_after == KolStatus.TRUSTED),
            now_ts=now_ts,
        )
        if not kept:
            scan_res["reject_summary"][reject_key] = (
                scan_res["reject_summary"].get(reject_key, 0) + 1
            )
            scan_res["videos_rejected"] = int(scan_res.get("videos_rejected") or 0) + 1
            if reject_key == "chinese_text_overlay":
                scan_res["videos_passing"] = max(0, int(scan_res.get("videos_passing") or 0) - 1)
            if updated_kol is not None:
                for ku in scan_res.get("kol_updates") or []:
                    if ku.get("sec_uid") == updated_kol.sec_uid:
                        ku["new_status"] = updated_kol.status
                        ku["trust_score"] = updated_kol.trust_score
                        if reject_key == "chinese_text_overlay":
                            ku["passing"] = max(0, int(ku.get("passing") or 0) - 1)
                            ku["rejected"] = int(ku.get("rejected") or 0) + 1
            return False

        item = res.to_dict()
        item["score"] = entry["score"]
        if is_top_fill:
            item["top_fill"] = True
        scan_res["downloaded"].append(item)
        scan_res["videos_downloaded"] += 1
        return True

    def _download_ranked_metadata_pool(
        self,
        scan_res: dict[str, Any],
        clean_bucket: list[dict[str, Any]],
        reserve_pool: list[dict[str, Any]],
        *,
        min_target: int,
        max_budget: int,
        pool_target: int,
        dry_run: bool,
        now_ts: int,
    ) -> None:
        """Phase 2: rank all vetted clean metadata globally by score and download Top N (Method A diversity)."""
        by_id: dict[str, dict[str, Any]] = {}
        for entry in clean_bucket:
            aid = entry["candidate"].metadata.aweme_id
            if not aid or self.repo.has_downloaded(aid):
                continue
            prev = by_id.get(aid)
            if prev is None or entry["score"] > prev["score"]:
                by_id[aid] = entry

        ranked_clean = sorted(
            by_id.values(),
            key=lambda e: (-e["score"], -e["candidate"].metadata.digg_count),
        )
        scan_res["metadata_pool_count"] = len(ranked_clean)
        scan_res["metadata_pool_target"] = pool_target
        scan_res["metadata_pool_top"] = [
            {
                "aweme_id": e["candidate"].metadata.aweme_id,
                "kol_sec_uid": e.get("sec_uid") or e["candidate"].metadata.author_sec_uid,
                "author_name": e["candidate"].metadata.author_name,
                "score": e["score"],
                "digg_count": e["candidate"].metadata.digg_count,
                "collect_count": e["candidate"].metadata.collect_count,
                "desc": e["candidate"].metadata.desc,
            }
            for e in ranked_clean[:15]
        ]

        if dry_run or max_budget <= 0:
            return

        picked_ids: set[str] = set()
        taken_per_kol: dict[str, int] = {}

        # Method A - Pass 1: Diversity-aware global top-down (strict per-KOL cap so Top N spans multiple KOLs)
        max_div = self.cfg.scoring.max_diversity_per_kol
        for entry in ranked_clean:
            if scan_res["videos_downloaded"] >= max_budget:
                break
            aid = entry["candidate"].metadata.aweme_id
            uid = entry.get("sec_uid") or entry["candidate"].metadata.author_sec_uid
            base_cap = int(entry.get("kol_cap") or self.cfg.scoring.max_downloads_per_kol)
            kol_cap = min(base_cap, max_div) if max_div > 0 else base_cap
            if uid and taken_per_kol.get(uid, 0) >= kol_cap:
                continue
            if self._try_download_pool_entry(entry, scan_res, is_top_fill=False, now_ts=now_ts):
                picked_ids.add(aid)
                if uid:
                    taken_per_kol[uid] = taken_per_kol.get(uid, 0) + 1

        # Method A - Pass 2: If below min_target, relax per-KOL cap on remaining clean passing metadata
        if scan_res["videos_downloaded"] < min_target:
            for entry in ranked_clean:
                if scan_res["videos_downloaded"] >= min_target or scan_res["videos_downloaded"] >= max_budget:
                    break
                aid = entry["candidate"].metadata.aweme_id
                if aid in picked_ids:
                    continue
                if self._try_download_pool_entry(entry, scan_res, is_top_fill=True, now_ts=now_ts):
                    picked_ids.add(aid)
                    scan_res["top_fill_count"] = scan_res.get("top_fill_count", 0) + 1

        # Method A - Pass 3: Reserve pool (structurally clean, 0 reject_keywords, niche-safe) only if still < min_target
        if scan_res["videos_downloaded"] < min_target and reserve_pool:
            best_reserve: dict[str, dict[str, Any]] = {}
            for entry in reserve_pool:
                aid = entry["candidate"].metadata.aweme_id
                if not aid or aid in picked_ids or aid in by_id:
                    continue
                prev = best_reserve.get(aid)
                key_cur = (entry["tier"], -entry["score"], -entry["candidate"].metadata.digg_count)
                if prev is None or key_cur < (
                    prev["tier"],
                    -prev["score"],
                    -prev["candidate"].metadata.digg_count,
                ):
                    best_reserve[aid] = entry

            ordered_res = sorted(
                best_reserve.values(),
                key=lambda e: (e["tier"], -e["score"], -e["candidate"].metadata.digg_count),
            )
            for entry in ordered_res:
                if scan_res["videos_downloaded"] >= min_target or scan_res["videos_downloaded"] >= max_budget:
                    break
                if self._try_download_pool_entry(entry, scan_res, is_top_fill=True, now_ts=now_ts):
                    picked_ids.add(entry["candidate"].metadata.aweme_id)
                    scan_res["top_fill_count"] = scan_res.get("top_fill_count", 0) + 1

        if scan_res["videos_downloaded"] > 0:
            run_id = int(scan_res.get("run_id") or 0)
            if run_id > 0:
                self.repo.add_run_downloads(run_id, scan_res["videos_downloaded"])

    def run_auto(
        self,
        *,
        limit_kols: int = 5,
        max_downloads: int | None = None,
        ignore_cooldown: bool = False,
        dry_run: bool = False,
        force_discover: bool = False,
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        """Two-phase continuous cycle: (1) vet clean metadata pool up to target -> (2) global Top-N download."""
        ts = now_ts if now_ts is not None else int(time.time())
        reject_res = self.process_reject_folder()
        unpaused_res = self.repo.unpause_expired_kols(now_ts=ts)
        prune_res = self.kol_manager.prune_stale_kols(now_ts=ts)

        edited_dir = self.cfg.edited_dir or (self.cfg.raw_dir.parent / "2_edited")
        remaining_edited = (
            [p for p in edited_dir.glob("*.mp4") if p.is_file()]
            if edited_dir.exists()
            else []
        )
        if (
            self.cfg.require_empty_edited_before_scout
            and not force_discover
            and remaining_edited
        ):
            capacity_pruned = self.kol_manager.enforce_active_capacity(
                self.cfg.kol_lifecycle.max_active_kols
            )
            active_after = self.repo.list_kols([KolStatus.TRUSTED, KolStatus.TRIAL])
            return {
                "reject_folder": reject_res,
                "unpaused_kols": unpaused_res,
                "prune": prune_res,
                "capacity_pruned": capacity_pruned,
                "skipped_reason": "edited_queue_not_empty",
                "edited_remaining_count": len(remaining_edited),
                "auto_discovered": False,
                "discover": None,
                "scan": {
                    "kols_checked": 0,
                    "kols_skipped_cooldown": 0,
                    "next_due_in_sec": 0,
                    "videos_seen": 0,
                    "videos_downloaded": 0,
                    "downloaded": [],
                    "reject_summary": {},
                    "kol_updates": [],
                    "errors": [],
                    "metadata_pool_count": 0,
                    "metadata_pool_target": max(0, self.cfg.scoring.metadata_pool_target),
                    "metadata_pool_top": [],
                },
                "keyword_evaluation": {"promoted": [], "removed": []},
                "keyword_suggestions": self.repo.get_hashtag_suggestions(
                    self.cfg.discovery_keywords,
                    self.cfg.video_filter.reject_keywords,
                ),
                "active_kols_count": len(active_after),
            }

        last_discover_ts = self.repo.get_last_run_time("search_discover")
        discover_cooldown_sec = self.cfg.kol_lifecycle.discover_cooldown_hours * 3600
        needs_discover = bool(self.cfg.discovery_keywords) and (
            force_discover
            or ignore_cooldown
            or (last_discover_ts == 0)
            or (ts - last_discover_ts) >= discover_cooldown_sec
        )

        has_due_kols = ignore_cooldown or bool(
            self.repo.get_due_kols(
                limit=1,
                normal_cooldown_sec=self.cfg.kol_lifecycle.kol_scan_cooldown_hours * 3600,
                downgraded_cooldown_sec=self.cfg.kol_lifecycle.downgraded_scan_cooldown_hours * 3600,
                now_ts=ts,
            )
        )

        effective_cap = (
            max_downloads
            if max_downloads is not None
            else self.cfg.scoring.max_downloads_per_run
        )
        target_floor = min(max(0, self.cfg.scoring.min_downloads_per_run), max(0, effective_cap))
        pool_target = max(0, self.cfg.scoring.metadata_pool_target)
        metadata_bucket: list[dict[str, Any]] = []
        reserve_pool: list[dict[str, Any]] = []
        scanned_uids: set[str] = set()
        discover_res: dict[str, Any] | None = None

        if needs_discover or has_due_kols:
            with self._browser_session():
                if needs_discover:
                    discover_res = self.discover_kols(
                        select_optimal=not force_discover,
                        limit_keywords=(
                            None if force_discover else self.cfg.kol_lifecycle.keywords_per_run
                        ),
                        _session_pool=reserve_pool,
                        now_ts=ts,
                    )

                scan_res = self.scan_kols(
                    limit_kols=limit_kols,
                    max_downloads=max_downloads,
                    ignore_cooldown=ignore_cooldown,
                    dry_run=dry_run,
                    collect_only=True,
                    _collect_bucket=metadata_bucket,
                    _session_pool=reserve_pool,
                    now_ts=ts,
                )
                scanned_uids.update(u["sec_uid"] for u in scan_res["kol_updates"])

                # Expand Phase 1 pool until BOTH `metadata_pool_target` AND `min_distinct_kols_in_pool` are met
                expand_target = max(pool_target, target_floor) if (target_floor > 0 or pool_target > 0) else 0
                min_distinct_target = (
                    max(0, self.cfg.scoring.min_distinct_kols_in_pool) if expand_target > 0 else 0
                )
                should_expand_keywords = target_floor > 0 or force_discover
                if not dry_run and expand_target > 0:
                    def _pool_ready() -> bool:
                        unique_ids = {
                            e["candidate"].metadata.aweme_id
                            for e in metadata_bucket
                            if e["candidate"].metadata.aweme_id
                        }
                        distinct_kols = {
                            (e.get("sec_uid") or e["candidate"].metadata.author_sec_uid)
                            for e in metadata_bucket
                            if (e.get("sec_uid") or e["candidate"].metadata.author_sec_uid)
                        }
                        return (
                            len(unique_ids) >= expand_target
                            and len(distinct_kols) >= min_distinct_target
                        )

                    # 1a. Scan any remaining due active KOLs until pool satisfies both video & KOL counts
                    for _ in range(5):
                        if _pool_ready():
                            break
                        more_due = self.repo.get_due_kols(
                            limit=1,
                            normal_cooldown_sec=(
                                0 if ignore_cooldown else self.cfg.kol_lifecycle.kol_scan_cooldown_hours * 3600
                            ),
                            downgraded_cooldown_sec=(
                                0 if ignore_cooldown else self.cfg.kol_lifecycle.downgraded_scan_cooldown_hours * 3600
                            ),
                            exclude_sec_uids=tuple(sorted(scanned_uids)),
                            now_ts=ts,
                        )
                        if not more_due:
                            break
                        extra_scan = self.scan_kols(
                            limit_kols=limit_kols,
                            max_downloads=max_downloads,
                            ignore_cooldown=ignore_cooldown,
                            dry_run=dry_run,
                            collect_only=True,
                            exclude_sec_uids=scanned_uids,
                            _collect_bucket=metadata_bucket,
                            _session_pool=reserve_pool,
                            now_ts=ts,
                        )
                        scanned_uids.update(u["sec_uid"] for u in extra_scan["kol_updates"])
                        self._merge_scan_results(scan_res, extra_scan)

                    # 1b. If pool still lacks volume or distinct KOLs, rotate untried keywords & scan newcomers
                    searched_kws = set(discover_res["keywords"]) if discover_res else set()
                    if should_expand_keywords:
                        for _ in range(5):
                            if _pool_ready():
                                break
                            untried_kws = [
                                kw for kw in self.cfg.discovery_keywords if kw not in searched_kws
                            ]
                            if not untried_kws:
                                break
                            next_kws = self.repo.select_optimal_keywords(
                                untried_kws, limit=1, now_ts=ts
                            )
                            if not next_kws:
                                break
                            searched_kws.update(next_kws)
                            extra_disc = self.discover_kols(
                                keywords=next_kws,
                                _session_pool=reserve_pool,
                                now_ts=ts,
                            )
                            if discover_res is None:
                                discover_res = extra_disc
                            else:
                                self._merge_discover_results(discover_res, extra_disc)

                            if extra_disc["new_kols_added"] > 0:
                                extra_scan = self.scan_kols(
                                    limit_kols=max(limit_kols, extra_disc["new_kols_added"]),
                                    max_downloads=max_downloads,
                                    ignore_cooldown=True,
                                    dry_run=dry_run,
                                    collect_only=True,
                                    exclude_sec_uids=scanned_uids,
                                    _collect_bucket=metadata_bucket,
                                    _session_pool=reserve_pool,
                                    now_ts=ts,
                                )
                                scanned_uids.update(u["sec_uid"] for u in extra_scan["kol_updates"])
                                self._merge_scan_results(scan_res, extra_scan)

                # Phase 2: Global Top-Down ranking & Method-A download from vetted clean metadata
                self._download_ranked_metadata_pool(
                    scan_res,
                    metadata_bucket,
                    reserve_pool,
                    min_target=target_floor,
                    max_budget=effective_cap,
                    pool_target=pool_target,
                    dry_run=dry_run,
                    now_ts=ts,
                )
        else:
            scan_res = self.scan_kols(
                limit_kols=limit_kols,
                max_downloads=max_downloads,
                ignore_cooldown=ignore_cooldown,
                dry_run=dry_run,
                collect_only=True,
                _collect_bucket=metadata_bucket,
                _session_pool=reserve_pool,
                now_ts=ts,
            )
            scan_res["metadata_pool_count"] = 0
            scan_res["metadata_pool_target"] = pool_target
            scan_res["metadata_pool_top"] = []

        capacity_pruned = self.kol_manager.enforce_active_capacity(
            self.cfg.kol_lifecycle.max_active_kols
        )
        keyword_eval: dict[str, list[dict]] = {"promoted": [], "removed": []}
        if self.config_path is not None and self.cfg.discovery_keywords:
            keyword_eval = self.kol_manager.evaluate_keywords(
                self.config_path, self.cfg.discovery_keywords
            )
            if keyword_eval["removed"]:
                removed_set = {r["keyword"] for r in keyword_eval["removed"]}
                self.cfg.discovery_keywords = [
                    kw for kw in self.cfg.discovery_keywords if kw not in removed_set
                ]

        keyword_suggestions = self.repo.get_hashtag_suggestions(
            self.cfg.discovery_keywords,
            self.cfg.video_filter.reject_keywords,
        )
        active_after = self.repo.list_kols([KolStatus.TRUSTED, KolStatus.TRIAL])
        return {
            "reject_folder": reject_res,
            "unpaused_kols": unpaused_res,
            "prune": prune_res,
            "capacity_pruned": capacity_pruned,
            "auto_discovered": discover_res is not None,
            "discover": discover_res,
            "scan": scan_res,
            "keyword_evaluation": keyword_eval,
            "keyword_suggestions": keyword_suggestions,
            "active_kols_count": len(active_after),
        }
