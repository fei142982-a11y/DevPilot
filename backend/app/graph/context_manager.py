"""Context engineering: token estimator, sliding window, and working-memory digest compression."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any


def estimate_tokens(text: str) -> int:
    """Fast heuristic token estimator for mixed Chinese/English technical text."""
    if not text:
        return 0
    cjk_count = len(re.findall(r"[\u4e00-\u9fff]", text))
    other_count = len(text) - cjk_count
    # Empirically ~1.2 tokens per CJK char, ~0.28 tokens per ASCII char
    return max(1, int(math.ceil(cjk_count * 1.2 + other_count * 0.28)))


def estimate_messages_tokens(messages: list[dict[str, Any]]) -> int:
    total = 0
    for msg in messages:
        total += 6
        content = msg.get("content")
        if isinstance(content, str):
            total += estimate_tokens(content)
        elif content is not None:
            total += estimate_tokens(json.dumps(content, ensure_ascii=False, default=str))
    return total


def summarize_observation(obs: dict[str, Any], max_chars: int = 260) -> str:
    """Condense a single tool observation into a high-signal fact line preserving paths/codes."""
    tool = obs.get("tool_name", "unknown")
    ok = obs.get("ok", False)
    args = obs.get("arguments") or {}
    args_brief = ", ".join(f"{k}={str(v)[:40]}" for k, v in list(args.items())[:3])
    if not ok:
        err = str(obs.get("error") or obs.get("output_text") or "failed")[:160]
        return f"- [{tool}({args_brief})] ERROR: {err}"

    payload = obs.get("output")
    if isinstance(payload, dict):
        if "matches" in payload and isinstance(payload["matches"], list):
            hits = [
                f"{m.get('path')}:{m.get('line')}"
                for m in payload["matches"][:5]
                if isinstance(m, dict)
            ]
            return f"- [{tool}({args_brief})] {payload.get('count', len(hits))} matches -> {', '.join(hits)}"
        if "symbols" in payload and isinstance(payload["symbols"], list):
            syms = [
                f"{s.get('name')}@{s.get('path')}:{s.get('start_line')}-{s.get('end_line')}"
                for s in payload["symbols"][:4]
                if isinstance(s, dict)
            ]
            return f"- [{tool}({args_brief})] symbols: {', '.join(syms)}"
        if "results" in payload and isinstance(payload["results"], list):
            docs = [
                f"{r.get('path')}#{r.get('heading')}"
                for r in payload["results"][:4]
                if isinstance(r, dict)
            ]
            return f"- [{tool}({args_brief})] docs: {', '.join(docs)}"
        if "files" in payload and isinstance(payload["files"], list):
            paths = [f.get("path", "") for f in payload["files"][:8] if isinstance(f, dict)]
            return f"- [{tool}({args_brief})] {payload.get('count', len(paths))} files: {', '.join(paths)}"
        if "passed" in payload and "returncode" in payload:
            summary_line = str(payload.get("stdout", "")).strip().splitlines()[-1:] or [""]
            return f"- [{tool}({args_brief})] passed={payload.get('passed')} rc={payload.get('returncode')} ({summary_line[0][:100]})"
        if "path" in payload and "start_line" in payload:
            return (
                f"- [{tool}({args_brief})] read {payload.get('path')} "
                f"L{payload.get('start_line')}-{payload.get('end_line')}/{payload.get('total_lines')}"
            )

    raw_text = str(obs.get("output_text") or payload or "").replace("\n", " ").strip()
    return f"- [{tool}({args_brief})] {raw_text[:max_chars]}"


@dataclass
class CompressionResult:
    digest: str
    recent_observations: list[dict[str, Any]]
    saved_tokens: int
    compressed: bool


def compress_observations(
    observations: list[dict[str, Any]],
    *,
    existing_digest: str = "",
    window_size: int = 2,
    max_raw_tokens: int = 1400,
    enabled: bool = True,
) -> CompressionResult:
    """Sliding-window + structured digest compression for long tool trajectories."""
    if not observations or not enabled:
        return CompressionResult(
            digest=existing_digest,
            recent_observations=observations,
            saved_tokens=0,
            compressed=False,
        )

    raw_tokens = sum(
        estimate_tokens(str(o.get("output_text") or o.get("output") or "")) for o in observations
    )
    if len(observations) <= window_size and raw_tokens <= max_raw_tokens:
        return CompressionResult(
            digest=existing_digest,
            recent_observations=observations,
            saved_tokens=0,
            compressed=False,
        )

    keep_count = max(1, min(window_size, len(observations)))
    older = observations[:-keep_count]
    recent = observations[-keep_count:]

    # Trim oversized recent outputs slightly if even recent window exceeds budget
    trimmed_recent: list[dict[str, Any]] = []
    saved_from_trim = 0
    for item in recent:
        text = str(item.get("output_text") or "")
        if len(text) > 1200:
            new_item = dict(item)
            new_text = text[:1200] + f"\n...[context window trimmed {len(text) - 1200} chars]"
            saved_from_trim += max(0, estimate_tokens(text) - estimate_tokens(new_text))
            new_item["output_text"] = new_text
            trimmed_recent.append(new_item)
        else:
            trimmed_recent.append(item)

    if not older and saved_from_trim == 0:
        return CompressionResult(
            digest=existing_digest,
            recent_observations=trimmed_recent,
            saved_tokens=0,
            compressed=False,
        )

    older_raw_tokens = sum(
        estimate_tokens(str(o.get("output_text") or o.get("output") or "")) for o in older
    )
    digest_lines = [line for line in existing_digest.splitlines() if line.strip()]
    existing_set = set(digest_lines)
    for obs in older:
        line = summarize_observation(obs)
        if line not in existing_set:
            digest_lines.append(line)
            existing_set.add(line)

    new_digest = "\n".join(digest_lines[-20:])
    new_digest_tokens = estimate_tokens(new_digest) - estimate_tokens(existing_digest)
    saved = max(0, older_raw_tokens - max(0, new_digest_tokens)) + saved_from_trim

    return CompressionResult(
        digest=new_digest,
        recent_observations=trimmed_recent,
        saved_tokens=saved,
        compressed=saved > 0 or bool(older),
    )


def format_working_memory(digest: str, recent_observations: list[dict[str, Any]]) -> str:
    """Render compressed digest + recent full tool outputs for Executor/Critic/Synthesizer."""
    sections: list[str] = []
    if digest.strip():
        sections.append("### Early Evidence Digest (Compressed)\n" + digest.strip())
    if recent_observations:
        blocks: list[str] = []
        for idx, obs in enumerate(recent_observations, start=1):
            tool = obs.get("tool_name", "tool")
            args = json.dumps(obs.get("arguments") or {}, ensure_ascii=False)
            ok = obs.get("ok", False)
            body = str(obs.get("output_text") or obs.get("error") or obs.get("output") or "")
            blocks.append(f"[Evidence #{idx}] tool={tool} ok={ok} args={args}\n{body}")
        sections.append("### Recent Tool Outputs\n" + "\n\n".join(blocks))
    return "\n\n".join(sections) if sections else "(No tool observations yet)"
