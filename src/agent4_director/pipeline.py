"""Orchestration pipeline for Agent 4 (System Director & Analytics Brain)."""

from __future__ import annotations

import time
from typing import Any, Protocol

from src.agent3_publisher.config import load_publisher_config
from src.agent3_publisher.models import ScrapedPostMetrics
from src.agent3_publisher.repository import PublisherRepository
from src.agent3_publisher.vn_hashtag_radar import run_vn_hashtag_discovery
from src.agent4_director.config import DirectorConfig
from src.agent4_director.journal import (
    build_daily_journal,
    write_daily_journal_markdown,
)
from src.agent4_director.strategist import (
    apply_safe_directives,
    build_trending_insights,
    evaluate_published_feedback,
    generate_system_directives,
    inspect_system_inventory,
)
from src.common.config import load_scout_config


class MetricsSyncClientProtocol(Protocol):
    def sync_channel_metrics(
        self,
        *,
        max_posts: int = 20,
        fetch_video_analytics: bool = True,
    ) -> list[ScrapedPostMetrics]: ...


class DirectorPipeline:
    """Agent 4: syncs channel analytics, discovers VN trends, scores Agent 1/2/3, and issues system directives."""

    def __init__(
        self,
        cfg: DirectorConfig,
        repo: PublisherRepository,
        client: MetricsSyncClientProtocol | None = None,
    ) -> None:
        self.cfg = cfg
        self.repo = repo
        self.client = client

    def discover_vn_tags(
        self,
        *,
        seed_queries: list[str] | None = None,
        max_queries: int | None = None,
        use_creative_center: bool | None = None,
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        """Scrape VN fashion hashtags, filter spam, persist to DB, and return Viet-Trung bridge."""
        publisher_cfg = load_publisher_config(self.cfg.paths.publisher_config_path)
        return run_vn_hashtag_discovery(
            self.repo,
            publisher_cfg.hashtag_radar,
            self.client,
            seed_queries=seed_queries,
            max_queries=max_queries,
            use_creative_center=use_creative_center,
            now_ts=now_ts,
        )

    def run_cycle(
        self,
        *,
        sync_tiktok: bool = True,
        apply_directives: bool | None = None,
        max_posts: int | None = None,
        fetch_video_analytics: bool | None = None,
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        """Execute one full Director cycle: Sync -> Score Feedback -> Diagnose -> Issue Directives."""
        ts = now_ts if now_ts is not None else int(time.time())
        eff_max = max(1, int(max_posts if max_posts is not None else self.cfg.strategy.sync_max_posts))
        eff_analytics = (
            self.cfg.strategy.fetch_video_analytics
            if fetch_video_analytics is None
            else fetch_video_analytics
        )

        scraped: list[ScrapedPostMetrics] = []
        updated_metrics: list[dict[str, Any]] = []
        unmatched: list[dict[str, Any]] = []

        if sync_tiktok and self.client is not None and hasattr(self.client, "sync_channel_metrics"):
            scraped = self.client.sync_channel_metrics(
                max_posts=eff_max,
                fetch_video_analytics=eff_analytics,
            )
            for item in scraped:
                m_res = self.repo.update_published_metrics(item, now_ts=ts)
                if m_res is not None:
                    updated_metrics.append(m_res)
                else:
                    unmatched.append(
                        {
                            "tiktok_video_id": item.tiktok_video_id,
                            "tiktok_url": item.tiktok_url,
                            "caption": item.caption[:60],
                            "views": item.views,
                        }
                    )

        feedback_summary = evaluate_published_feedback(
            self.repo,
            self.cfg.feedback,
            bad_hashtag_uses_threshold=self.cfg.feedback.bad_hashtag_uses_threshold,
            now_ts=ts,
        )

        published_rows = self.repo.get_published_analytics_rows(limit=200)
        insights = build_trending_insights(published_rows)
        inventory = inspect_system_inventory(self.repo.conn, self.cfg)
        bridge = self.repo.get_viet_trung_bridge_sources()
        scout_cfg = load_scout_config(self.cfg.paths.scout_config_path)
        publisher_cfg = load_publisher_config(self.cfg.paths.publisher_config_path)

        directives = generate_system_directives(
            inventory=inventory,
            insights=insights,
            bridge=bridge,
            published_rows=published_rows,
            director_cfg=self.cfg,
            scout_cfg=scout_cfg,
            publisher_cfg=publisher_cfg,
            now_ts=ts,
        )

        eff_apply = (
            self.cfg.strategy.auto_apply_safe_actions
            if apply_directives is None
            else apply_directives
        )
        applied_actions = (
            apply_safe_directives(self.repo.conn, directives, self.cfg, now_ts=ts)
            if eff_apply
            else []
        )

        sync_ran = bool(sync_tiktok and self.client is not None and hasattr(self.client, "sync_channel_metrics"))
        possible_dom_drift = sync_ran and len(scraped) == 0 and len(published_rows) > 0
        sync_payload = {
            "enabled": sync_ran,
            "scraped_count": len(scraped),
            "matched_count": len(updated_metrics),
            "unmatched_count": len(unmatched),
            "possible_dom_drift": possible_dom_drift,
            "updated_metrics": updated_metrics,
            "unmatched": unmatched,
        }
        daily_journal = build_daily_journal(
            self.repo.conn,
            self.cfg,
            sync_summary=sync_payload,
            inventory=inventory,
            now_ts=ts,
        )
        journal_path = write_daily_journal_markdown(daily_journal, self.cfg.paths.journals_dir)

        return {
            "sync": sync_payload,
            "feedback": feedback_summary,
            "inventory": inventory,
            "insights": insights,
            "viet_trung_bridge": bridge,
            "directives": directives,
            "applied_actions": applied_actions,
            "daily_journal": daily_journal,
            "journal_path": str(journal_path),
        }
