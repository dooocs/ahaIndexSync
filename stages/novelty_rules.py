"""Pure deterministic rules, search-footprint classifier, prompts, and sanitizer for 今日新东西 (novelty spotlight)."""

from __future__ import annotations

from datetime import date, datetime
import json
import re
from typing import Any
from urllib.parse import unquote, urlsplit

NOVELTY_KIND_LABELS: dict[str, str] = {
    "new_concept": "新概念",
    "new_product": "新产品",
    "new_repo": "新仓库",
}

_INELIGIBLE_CONTENT_TYPES = frozenset({"paper", "papers", "hf_papers", "tweet_digest"})

_OFF_TOPIC_NODES = frozenset({
    "情感",
    "情感问题",
    "生活",
    "健康",
    "亲子",
    "二手交易",
    "水深火热",
    "相亲",
    "婚姻",
    "职场",
})

_TOY_OR_LIST_REPO_KEYWORDS = (
    "awesome-",
    "awesome ",
    "roadmap",
    "cheatsheet",
    "cheat-sheet",
    "dotfiles",
    "wallpaper",
    "interview",
    "tutorial",
    "course",
    "video-museum",
    "失传视频",
    "面试",
    "八股",
    "电子书",
    "教学级",
    "微型gpt",
    "microgpt",
    "icon-pack",
)

_FAKE_MIRROR_HINTS = (
    "windows 版",
    "windows版",
    "汉化版",
    "破解版",
    "免安装版",
    "绿色版",
    "一键安装包",
)

_NON_REPO_GITHUB_ROOTS = frozenset({
    "about",
    "blog",
    "collections",
    "customer-stories",
    "enterprise",
    "events",
    "explore",
    "features",
    "login",
    "marketplace",
    "notifications",
    "orgs",
    "pricing",
    "readme",
    "search",
    "security",
    "settings",
    "signup",
    "sponsors",
    "topics",
    "trending",
})

_SHARED_HOSTING_DOMAINS = frozenset({
    "github.com",
    "www.github.com",
    "raw.githubusercontent.com",
    "gist.github.com",
    "gitlab.com",
    "codeberg.org",
    "huggingface.co",
    "news.ycombinator.com",
    "v2ex.com",
    "www.v2ex.com",
    "linux.do",
    "www.linux.do",
    "reddit.com",
    "www.reddit.com",
    "old.reddit.com",
    "x.com",
    "twitter.com",
    "medium.com",
    "substack.com",
    "dev.to",
    "producthunt.com",
    "www.producthunt.com",
    "devhunt.org",
    "uneed.best",
    "www.uneed.best",
    "microlaunch.net",
    "trustmrr.com",
    "zhihu.com",
    "zhuanlan.zhihu.com",
    "juejin.cn",
    "mp.weixin.qq.com",
    "36kr.com",
    "huxiu.com",
    "www.huxiu.com",
    "solidot.org",
    "www.solidot.org",
    "ithome.com",
    "www.ithome.com",
    "sspai.com",
    "youtube.com",
    "www.youtube.com",
    "arxiv.org",
})

_GENERIC_REPO_SLUGS = frozenset({
    "ai",
    "agent",
    "agents",
    "api",
    "app",
    "assistant",
    "benchmark",
    "blog",
    "bot",
    "browser",
    "chat",
    "cli",
    "client",
    "cloud",
    "code",
    "core",
    "dashboard",
    "data",
    "demo",
    "desktop",
    "dev",
    "docs",
    "engine",
    "eval",
    "evals",
    "gateway",
    "gui",
    "hub",
    "ide",
    "infra",
    "kernel",
    "kit",
    "lab",
    "labs",
    "llm",
    "local",
    "mcp",
    "mcp-server",
    "memory",
    "model",
    "models",
    "next",
    "node",
    "notes",
    "ocr",
    "open",
    "os",
    "platform",
    "plugin",
    "plugins",
    "portal",
    "proxy",
    "python",
    "rag",
    "router",
    "runtime",
    "rust",
    "sandbox",
    "sdk",
    "search",
    "server",
    "service",
    "shell",
    "site",
    "skills",
    "starter",
    "studio",
    "sync",
    "template",
    "terminal",
    "test",
    "tool",
    "tools",
    "ui",
    "utils",
    "voice",
    "web",
    "webui",
    "worker",
    "workflow",
})

# Established companies, models, frameworks, and already-mainstream AI terms
# that must NEVER be crowned as "搜索引擎搜不到的新词 / 今日新东西".
WELL_KNOWN_ENTITIES = frozenset({
    "openai",
    "chatgpt",
    "gpt",
    "gpt-4",
    "gpt-4o",
    "gpt-4.1",
    "gpt-4.5",
    "gpt-5",
    "codex",
    "sora",
    "whisper",
    "anthropic",
    "claude",
    "claude code",
    "claude 3",
    "claude 3.5",
    "claude 3.7",
    "claude 4",
    "google",
    "deepmind",
    "google deepmind",
    "gemini",
    "gemma",
    "notebooklm",
    "ai studio",
    "vertex ai",
    "antigravity",
    "meta",
    "llama",
    "llama 3",
    "llama 4",
    "pytorch",
    "react",
    "stylex",
    "microsoft",
    "azure",
    "github",
    "github copilot",
    "copilot",
    "vscode",
    "vs code",
    "typescript",
    "playwright",
    "apple",
    "mlx",
    "swift",
    "swiftui",
    "xcode",
    "safari",
    "webkit",
    "nvidia",
    "cuda",
    "tensorrt",
    "blackwell",
    "triton",
    "nim",
    "deepseek",
    "deepseek-r1",
    "deepseek-v3",
    "qwen",
    "qwen2.5",
    "qwen3",
    "qwq",
    "tongyi",
    "aliyun",
    "mistral",
    "mixtral",
    "codestral",
    "cohere",
    "xai",
    "grok",
    "amazon",
    "aws",
    "bedrock",
    "cloudflare",
    "workers",
    "vercel",
    "nextjs",
    "next.js",
    "v0",
    "turbopack",
    "supabase",
    "firebase",
    "neon",
    "planetscale",
    "turso",
    "upstash",
    "cursor",
    "windsurf",
    "codeium",
    "zed",
    "neovim",
    "vim",
    "emacs",
    "jetbrains",
    "devin",
    "cognition",
    "replit",
    "bolt",
    "bolt.new",
    "lovable",
    "manus",
    "perplexity",
    "poe",
    "character.ai",
    "midjourney",
    "runway",
    "elevenlabs",
    "suno",
    "udio",
    "stability ai",
    "stable diffusion",
    "flux",
    "comfyui",
    "huggingface",
    "hugging face",
    "transformers",
    "diffusers",
    "gradio",
    "ollama",
    "vllm",
    "sglang",
    "llama.cpp",
    "gguf",
    "lm studio",
    "open-webui",
    "open webui",
    "openrouter",
    "together ai",
    "groq",
    "fireworks ai",
    "siliconflow",
    "langchain",
    "langgraph",
    "langsmith",
    "llamaindex",
    "dspy",
    "autogen",
    "crewai",
    "pydantic",
    "pydanticai",
    "pydantic-ai",
    "fastapi",
    "dify",
    "n8n",
    "ragflow",
    "flowise",
    "langflow",
    "firecrawl",
    "jina",
    "tavily",
    "exa",
    "browserbase",
    "stagehand",
    "steel",
    "e2b",
    "modal",
    "daytona",
    "fly.io",
    "railway",
    "render",
    "astro",
    "vue",
    "svelte",
    "sveltekit",
    "nuxt",
    "tailwind",
    "tailwindcss",
    "shadcn",
    "shadcn/ui",
    "vite",
    "bun",
    "deno",
    "nodejs",
    "node.js",
    "python",
    "rust",
    "golang",
    "zig",
    "mojo",
    "java",
    "kotlin",
    "c++",
    "wasm",
    "webassembly",
    "webgpu",
    "webrtc",
    "docker",
    "kubernetes",
    "k8s",
    "cncf",
    "linux",
    "ubuntu",
    "debian",
    "arch",
    "nixos",
    "postgres",
    "postgresql",
    "pgvector",
    "sqlite",
    "duckdb",
    "clickhouse",
    "redis",
    "valkey",
    "kafka",
    "ray",
    "spark",
    "notion",
    "obsidian",
    "figma",
    "linear",
    "raycast",
    "stripe",
    "discord",
    "telegram",
    "slack",
    "chrome",
    "firefox",
    # Well-known existing concepts & acronyms
    "ai",
    "agi",
    "asi",
    "llm",
    "llms",
    "vlm",
    "slm",
    "rag",
    "graphrag",
    "agent",
    "agents",
    "ai agent",
    "ai agents",
    "multi-agent",
    "agentic",
    "agentic workflow",
    "agentic ai",
    "mcp",
    "model context protocol",
    "a2a",
    "agent2agent",
    "context engineering",
    "prompt engineering",
    "vibe coding",
    "computer use",
    "browser use",
    "browser-use",
    "openmanus",
    "function calling",
    "tool use",
    "prompt caching",
    "kv cache",
    "flashattention",
    "speculative decoding",
    "fine-tuning",
    "lora",
    "qlora",
    "rlhf",
    "dpo",
    "grpo",
    "moe",
    "mixture of experts",
    "chain of thought",
    "cot",
    "test-time compute",
    "scaling law",
    "world model",
    "diffusion",
    "autoregressive",
    "embedding",
    "embeddings",
    "vector database",
    "ocr",
    "tts",
    "asr",
    "stt",
    "webrtc",
    "saas",
    "open source",
    "开源",
    "开源项目",
    "大模型",
    "智能体",
    "独立开发",
    "独立开发者",
    "提示词",
    "上下文工程",
})

_GENERIC_TERM_PATTERNS = re.compile(
    r"^(?:"
    r"v?\d+(?:\.\d+){0,3}[a-z0-9-]*"
    r"|20\d{2}(?:-\d{1,2})?"
    r"|(?:new|open|free|fast|simple|local|mini|tiny|lite|pro|max|ultra|super|next|auto|smart|easy|ai|llm|mcp|rag|agent|code|dev|web|app|cli|sdk|api)"
    r"(?:\s+(?:ai|llm|mcp|rag|agent|agents|tool|tools|app|apps|repo|project|model|models|framework|platform|server|client|cli|sdk|api|system|engine))?"
    r")$",
    re.IGNORECASE,
)

_URL_DATE_YMD_RE = re.compile(r"/(20\d{2})[-/](0[1-9]|1[0-2])[-/](0[1-9]|[12]\d|3[01])(?:/|$|-)")
_URL_YEAR_RE = re.compile(r"/(20(?:1\d|2[0-9]))/")
_SHOW_LAUNCH_HN_RE = re.compile(
    r"^(?:Show|Launch)\s+HN\s*[:：]\s*([A-Za-z0-9][\w.+/-]{1,34}(?:\s+[A-Z][\w.+/-]{1,20}){0,2})\s*(?:[–—\-:：(|]|$)",
    re.IGNORECASE,
)
_INTRO_PRODUCT_RE = re.compile(
    r"^(?:Introducing|Announcing|Launching|Meet|Releasing)\s+([A-Z][\w.+-]{2,28}(?:\s+[A-Z][\w.+-]{1,20})?)\s*(?:[–—\-:：,!|]|$)"
)
_CJK_EMBEDDED_TOKEN_RE = re.compile(
    r"(?:[\u4e00-\u9fff：:，,\s]|^)([A-Z][a-z0-9]{3,22}|[a-z]{3,14}[A-Z][A-Za-z0-9]{1,14})(?=[\u4e00-\u9fff，,。！!：:\s]|$)"
)
_QUOTED_TERM_RE = re.compile(
    r"[「『“\"']([A-Za-z][\w.+_-]{2,32}(?:\s+[A-Za-z][\w.+_-]{2,20})?|[\u4e00-\u9fff]{3,12})[」』”\"']"
)
_COINED_TOKEN_RE = re.compile(
    r"\b([A-Z][a-z0-9]+[A-Z][A-Za-z0-9]{1,24}|[A-Za-z][A-Za-z0-9]{2,18}-[A-Za-z0-9][A-Za-z0-9-]{1,18})\b"
)
_MD_CLEAN_RE = re.compile(r"[#*`_~]+")
_META_FILLER_RE = re.compile(
    r"^(?:这是一个|这是一种|该项目是|该产品是|该概念是指?|简单来说[，,：:\s]*|通俗地说[，,：:\s]*)"
)


DEFAULT_NOVELTY_EXTRACT_PROMPT_TEMPLATE = """你是 AI 与开发者情报的新词抽取器。请检查以下候选条目，判断每条是否提出或发布了一个**具体的专有新概念/新术语、新产品名或新开源项目名**（值得去搜索引擎反查它是不是全网刚冒出来的新物种）。

排除规则：
- 大厂成熟模型/框架/工具（如 Claude、OpenAI、Gemini、LangChain、vLLM、Cursor、MCP 等）的常规更新、评测或教程，一律跳过（has_novel_term=false）；
- 纯经验总结、行业评论、宕机新闻、生活职场讨论且没有提出专有新造词/新产品的，填 has_novel_term=false。

候选列表：
{candidates_block}

请只输出合法 JSON：
{
  "items": [
    {
      "index": 1,
      "has_novel_term": true,
      "term": "精确专有名词或产品/概念名（<=32字）",
      "novelty_kind": "new_concept 或 new_product 或 new_repo"
    }
  ]
}"""


DEFAULT_NOVELTY_VERIFY_PROMPT_TEMPLATE = """你是「向上研究所」每周情报的首席“新物种侦探”（今日新东西栏目主编）。
我们要寻找放在周报第一条的【今日新东西】：它必须是一个**刚刚诞生、在搜索引擎里几乎搜不到历史痕迹的全新技术概念、首发新产品或全新开源仓库**。

系统已经对候选条目完成了确定性的【搜索引擎足迹探测】与【仓库/时间新鲜度校验】，数据如下：

候选原始标题：{raw_title}
中文导读标题：{processed_title}
来源：{source_name}（类型：{content_type}）
链接：{original_url}
初步抽取的待核验新词/标识：{candidate_term}（初步分类：{candidate_kind}）

【确定性外部足迹证据】
- 搜索查询词：{search_query}
- 全网非同源历史命中数：{prior_external_hits} 条（首发共鸣/同源命中：{launch_echo_hits} 条；判定级别：{footprint_label}）
- 代码仓库创建信息：{repo_freshness_note}
- 外部命中样本摘要：{search_samples_text}

【原文摘要与核心正文】
{body_excerpt}

请严格审查并输出合法的 JSON 对象（不要输出任何额外解释或 Markdown 代码块）：

is_genuine_new_thing:
  - true / false 布尔值
  - 只有同时满足以下 3 点才允许填 true：
    1. 它确实提出了一个新造的技术概念/范式/协议（new_concept）、刚发布的新产品/开发工具（new_product），或刚建仓不久的原创开源项目（new_repo）；
    2. 有真实的技术实质、代码实现或产品交付，绝不是标题党自嗨词、普通新闻事件、大厂成熟产品的常规小版本更新、也不是搬运复刻仓或 Awesome 汇总列表；
    3. 结合【外部足迹证据】确认该词/项目并非早已普及的老概念或老工具。

novelty_kind:
  - "new_concept" / "new_product" / "new_repo" 三选一（若 is_genuine_new_thing 为 false 填 "new_product" 占位即可）

term:
  - 这个“新东西”最精准、简洁的专有名称或仓库标识（不超过 32 个字符，如 "ZeroClaw"、"Agentic WAL"、"acme/lite-sandbox"）
  - 严禁填泛泛的通用词（如 "AI Agent"、"MCP"、"开源工具"）

one_liner:
  - 一句话纯文本中文定义“它到底是什么”（18-48 字，直击本质，禁止写“这是一个…”等废话前缀，禁止使用 Markdown 符号）

why_new:
  - 1 段纯文本中文（45-125 字），讲清楚它新在哪里：填补了什么之前没人做的空白、或者提出了什么反常规的新机制，以及为什么值得开发者第一时间关注（禁止使用 Markdown 符号）

worthiness_score:
  - 0-100 整数，代表它作为周报第一条【今日新东西】的首发含金量
  - 80-98：极具启发性的新概念/新协议、架构扎实且全网首发的新仓库或切中硬核痛点的新工具
  - 65-79：有明确新意和实用价值的首发新项目/新产品
  - 0-64：新意不足、包装大于实质、老生常谈或非新物种"""


def _parse_dict(val: Any) -> dict[str, Any]:
    if isinstance(val, dict):
        return val
    if isinstance(val, str) and val.strip():
        try:
            parsed = json.loads(val)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


def parse_iso_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    for candidate in (text[:10], text):
        try:
            return date.fromisoformat(candidate[:10])
        except ValueError:
            pass
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
        except ValueError:
            pass
    return None


def extract_github_owner_repo(url: str) -> tuple[str, str] | None:
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if host not in ("github.com", "www.github.com"):
        return None
    segs = [s for s in parts.path.split("/") if s]
    if len(segs) < 2:
        return None
    owner, repo = segs[0], segs[1]
    if owner.lower() in _NON_REPO_GITHUB_ROOTS:
        return None
    if len(segs) >= 3 and segs[2].lower() in ("issues", "pull", "discussions", "releases", "blob", "tree", "commit"):
        # Still belongs to owner/repo, unless it's a blog/non-repo path
        pass
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not owner or not repo:
        return None
    return owner, repo


def normalize_term_key(term: str) -> str:
    cleaned = re.sub(r"[\s_/.-]+", " ", (term or "").strip().lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def is_well_known_or_generic_term(term: str) -> tuple[bool, str]:
    raw = (term or "").strip()
    if not raw:
        return True, "empty_term"

    lowered = raw.lower().strip()
    norm = normalize_term_key(raw)
    if not norm:
        return True, "empty_term"

    # If owner/repo format, inspect both full name and repo slug
    if "/" in lowered and len(lowered.split("/")) == 2:
        owner_part, repo_part = [p.strip() for p in lowered.split("/", 1)]
        if lowered in WELL_KNOWN_ENTITIES or norm in WELL_KNOWN_ENTITIES:
            return True, f"well_known_entity:{lowered}"
        if owner_part in ("openai", "anthropics", "google", "google-deepmind", "facebookresearch", "meta-llama", "microsoft", "apple", "nvidia", "deepseek-ai", "qwenlm", "langchain-ai", "vercel") and repo_part in WELL_KNOWN_ENTITIES:
            return True, f"well_known_entity:{lowered}"
        if not repo_part or len(repo_part) < 2:
            return True, "too_short"
        return False, "ok"

    if lowered in WELL_KNOWN_ENTITIES or norm in WELL_KNOWN_ENTITIES:
        return True, f"well_known_entity:{norm}"

    # Strip trailing version numbers like "Claude 4.2" or "LangChain v0.4"
    without_ver_raw = re.sub(r"[\s-]+v?\d+(?:\.\d+)*[a-z0-9-]*$", "", lowered).strip()
    without_ver = normalize_term_key(without_ver_raw)
    if (without_ver_raw and without_ver_raw in WELL_KNOWN_ENTITIES) or (without_ver and without_ver in WELL_KNOWN_ENTITIES):
        return True, f"well_known_entity:{without_ver or without_ver_raw}"

    if _GENERIC_TERM_PATTERNS.match(raw) or _GENERIC_TERM_PATTERNS.match(norm):
        return True, f"generic_term:{norm}"

    has_cjk = bool(re.search(r"[\u4e00-\u9fff]", raw))
    if has_cjk:
        if len(raw) < 2 or len(raw) > 24:
            return True, "invalid_cjk_length"
    else:
        alnum = re.sub(r"[^A-Za-z0-9]", "", raw)
        if len(alnum) < 3 or len(raw) > 40:
            return True, "invalid_ascii_length"

    return False, "ok"


def check_novelty_eligibility(
    item: dict[str, Any],
    *,
    reference_date: str,
    max_repo_age_days: int = 14,
) -> tuple[bool, str]:
    """Deterministic pre-gate before spending search/LLM budget on an item."""
    ref = parse_iso_date(reference_date)
    if ref is None:
        raise ValueError(f"Invalid reference_date: {reference_date!r}")

    ctype = str(item.get("content_type") or "").strip().lower()
    source = str(item.get("source_name") or "").strip()
    source_lower = source.lower()
    if ctype in _INELIGIBLE_CONTENT_TYPES or re.search(r"\bpapers?\b", source_lower):
        return False, f"ineligible_edition_type:{ctype or source_lower}"

    tags = item.get("tags") or []
    if isinstance(tags, list) and any(str(t).strip().lower() == "deal" for t in tags):
        return False, "deal_excluded"

    extra = _parse_dict(item.get("extra"))
    metrics = _parse_dict(item.get("raw_metrics"))
    enrichment = _parse_dict(extra.get("enrichment"))
    v2ex = _parse_dict(enrichment.get("v2ex_digest"))
    node = str(v2ex.get("node") or extra.get("node") or "").strip()
    if node in _OFF_TOPIC_NODES:
        return False, f"off_topic_node:{node}"

    url = str(item.get("original_url") or item.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        return False, "missing_http_url"

    title_blob = " ".join([
        str(item.get("raw_title") or item.get("title") or ""),
        str(item.get("processed_title") or ""),
        str(item.get("summary") or ""),
        str(extra.get("description") or ""),
    ]).lower()

    if any(kw in title_blob for kw in _TOY_OR_LIST_REPO_KEYWORDS):
        return False, "toy_or_curated_list"

    forks_raw = metrics.get("forks", metrics.get("forks_count", extra.get("forks")))
    stars_raw = metrics.get("stars", metrics.get("stargazers_count", extra.get("stars")))
    forks = int(forks_raw) if isinstance(forks_raw, (int, float)) else None
    stars = int(stars_raw) if isinstance(stars_raw, (int, float)) else 0

    if forks is not None and forks == 0 and stars >= 80:
        return False, "zero_fork_suspicious_repo"
    if any(hint in title_blob for hint in _FAKE_MIRROR_HINTS) and (forks is not None and forks <= 1):
        return False, "fake_mirror_packaging"

    if bool(extra.get("fork") or metrics.get("fork")):
        return False, "repo_is_fork"

    gh_repo = extract_github_owner_repo(url)
    if gh_repo or ctype == "repo":
        created_raw = (
            extra.get("repo_created_at")
            or extra.get("created_at")
            or metrics.get("created_at")
        )
        created_dt = parse_iso_date(created_raw)
        if created_dt is not None:
            age_days = (ref - created_dt).days
            if age_days > max_repo_age_days:
                return False, f"repo_not_new:{age_days}d"

    return True, "ok"


def evaluate_repo_freshness(
    repo_meta: dict[str, Any] | None,
    *,
    reference_date: str,
    max_repo_age_days: int = 14,
) -> tuple[bool, str, int | None, str | None]:
    """
    Validate live or cached GitHub repo metadata.
    Returns (passed, reason, repo_age_days, repo_created_date_iso).
    """
    if not repo_meta or not isinstance(repo_meta, dict):
        return True, "no_repo_metadata", None, None

    ref = parse_iso_date(reference_date)
    if ref is None:
        raise ValueError(f"Invalid reference_date: {reference_date!r}")

    if bool(repo_meta.get("fork")):
        return False, "repo_is_fork", None, None
    if bool(repo_meta.get("archived")):
        return False, "repo_is_archived", None, None

    stars = int(repo_meta.get("stargazers_count") or repo_meta.get("stars") or 0)
    forks_val = repo_meta.get("forks_count", repo_meta.get("forks"))
    if isinstance(forks_val, (int, float)) and int(forks_val) == 0 and stars >= 80:
        return False, "zero_fork_suspicious_repo", None, None

    created_dt = parse_iso_date(repo_meta.get("created_at"))
    if created_dt is None:
        return True, "unknown_created_at", None, None

    age_days = max(0, (ref - created_dt).days)
    created_iso = created_dt.isoformat()
    if (ref - created_dt).days > max_repo_age_days:
        return False, f"repo_not_new:{(ref - created_dt).days}d", (ref - created_dt).days, created_iso

    return True, "ok", age_days, created_iso


def extract_novelty_candidate_heuristic(item: dict[str, Any]) -> dict[str, str] | None:
    """
    Extract (term, novelty_kind, search_query) deterministically from an item.
    Returns None if no distinctive coined term, product name, or repository identifier exists.
    """
    url = str(item.get("original_url") or item.get("url") or "").strip()
    ctype = str(item.get("content_type") or "").strip().lower()
    source = str(item.get("source_name") or "").strip()
    source_lower = source.lower()
    raw_title = str(item.get("raw_title") or item.get("title") or "").strip()
    proc_title = str(item.get("processed_title") or "").strip()
    extra = _parse_dict(item.get("extra"))

    # 1. GitHub repository URL -> new_repo
    gh = extract_github_owner_repo(url)
    if gh:
        owner, repo = gh
        full_name = f"{owner}/{repo}"
        repo_lower = repo.lower()
        if repo_lower in _GENERIC_REPO_SLUGS or len(re.sub(r"[^A-Za-z0-9]", "", repo)) < 4:
            term = full_name
            query = f'"{full_name}"'
        else:
            blocked, _ = is_well_known_or_generic_term(repo)
            if blocked:
                return None
            term = repo
            query = f'"{repo}"'
        blocked_full, _ = is_well_known_or_generic_term(full_name)
        if blocked_full:
            return None
        return {
            "term": term,
            "novelty_kind": "new_repo",
            "search_query": query,
            "repo_full_name": full_name,
        }

    # 2. Show HN / Launch HN -> new_product
    m_hn = _SHOW_LAUNCH_HN_RE.match(raw_title)
    if m_hn:
        cand = m_hn.group(1).strip()
        blocked, _ = is_well_known_or_generic_term(cand)
        if not blocked:
            return {
                "term": cand,
                "novelty_kind": "new_product",
                "search_query": f'"{cand}"',
                "repo_full_name": "",
            }

    # 2b. "Introducing / Announcing / Launching <Name>:"
    m_intro = _INTRO_PRODUCT_RE.match(raw_title)
    if m_intro:
        cand = m_intro.group(1).strip()
        blocked, _ = is_well_known_or_generic_term(cand)
        if not blocked:
            return {
                "term": cand,
                "novelty_kind": "new_product",
                "search_query": f'"{cand}"',
                "repo_full_name": "",
            }

    # 3. Product directory launches (Product Hunt, DevHunt, Uneed, MicroLaunch, TrustMRR)
    if ctype in ("product", "product_hunt") or source_lower in (
        "product hunt",
        "producthunt",
        "devhunt",
        "uneed",
        "microlaunch",
        "trustmrr",
    ):
        head = re.split(r"\s*[–—\-:：|（(]\s*", raw_title or proc_title, maxsplit=1)[0].strip()
        blocked, _ = is_well_known_or_generic_term(head)
        if head and not blocked:
            return {
                "term": head,
                "novelty_kind": "new_product",
                "search_query": f'"{head}"',
                "repo_full_name": "",
            }

    # 4. Quoted coined concept/term in title or processed_title
    for text_src in (raw_title, proc_title):
        for qm in _QUOTED_TERM_RE.finditer(text_src):
            cand = qm.group(1).strip()
            blocked, _ = is_well_known_or_generic_term(cand)
            if not blocked:
                kind = "new_concept" if ctype in ("article", "news", "blog") else "new_product"
                return {
                    "term": cand,
                    "novelty_kind": kind,
                    "search_query": f'"{cand}"',
                    "repo_full_name": "",
                }

    # 5. CamelCase or hyphenated coined identifier in title or tags
    for text_src in (raw_title, proc_title, " ".join(str(t) for t in (item.get("tags") or []))):
        for cm in _COINED_TOKEN_RE.finditer(text_src):
            cand = cm.group(1).strip()
            blocked, _ = is_well_known_or_generic_term(cand)
            if not blocked:
                kind = "new_product" if extra.get("website") else "new_concept"
                return {
                    "term": cand,
                    "novelty_kind": kind,
                    "search_query": f'"{cand}"',
                    "repo_full_name": "",
                }

    # 6. Proper-cased novel ASCII identifier embedded inside a Chinese sentence (e.g. "开源了新协议 Promptwire")
    for text_src in (raw_title, proc_title):
        if re.search(r"[\u4e00-\u9fff]", text_src):
            for em in _CJK_EMBEDDED_TOKEN_RE.finditer(text_src):
                cand = em.group(1).strip()
                blocked, _ = is_well_known_or_generic_term(cand)
                if not blocked:
                    kind = "new_product" if ctype not in ("article", "news", "blog") else "new_concept"
                    return {
                        "term": cand,
                        "novelty_kind": kind,
                        "search_query": f'"{cand}"',
                        "repo_full_name": "",
                    }

    return None


def sanitize_extracted_candidate(raw_entry: Any, item: dict[str, Any]) -> dict[str, str] | None:
    if not isinstance(raw_entry, dict) or raw_entry.get("has_novel_term") is not True:
        return None
    term = _clean_text(raw_entry.get("term"), 36)
    if not term:
        return None
    blocked, _ = is_well_known_or_generic_term(term)
    if blocked:
        return None
    kind = str(raw_entry.get("novelty_kind") or "new_concept").strip().lower()
    if kind not in NOVELTY_KIND_LABELS:
        kind = "new_concept"
    url = str(item.get("original_url") or item.get("url") or "").strip()
    gh = extract_github_owner_repo(url)
    repo_full = f"{gh[0]}/{gh[1]}" if gh else ""
    if gh:
        kind = "new_repo"
    return {
        "term": term,
        "novelty_kind": kind,
        "search_query": f'"{term}"',
        "repo_full_name": repo_full,
    }


def _extract_url_date(url: str) -> date | None:
    decoded = unquote(url or "")
    m = _URL_DATE_YMD_RE.search(decoded)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    ym = _URL_YEAR_RE.search(decoded)
    if ym:
        year = int(ym.group(1))
        return date(year, 1, 1)
    return None


def _compact_alnum(text: str) -> str:
    return re.sub(r"[\s_./-]+", "", (text or "").lower())


def result_mentions_term(result: dict[str, Any], term: str, repo_full_name: str = "") -> bool:
    """
    Verify that a search result actually contains the coined term (not a fuzzy fallback hit).
    """
    haystack = " ".join([
        str(result.get("title") or ""),
        str(result.get("content") or result.get("snippet") or ""),
        unquote(str(result.get("url") or "")),
    ]).lower()
    if not haystack.strip():
        return False

    targets = [t.strip().lower() for t in (term, repo_full_name) if t and t.strip()]
    for t in targets:
        if t in haystack:
            # For short ASCII tokens (<= 5 chars), enforce word boundary so "zclaw" or "mcpu" doesn't match inside words
            if re.fullmatch(r"[a-z0-9]{3,5}", t):
                if re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", haystack):
                    return True
            else:
                return True
        compact_t = _compact_alnum(t)
        if len(compact_t) >= 6 and compact_t in _compact_alnum(haystack):
            return True
    return False


def _registrable_custom_host(url: str) -> str:
    try:
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""
    if not host:
        return ""
    if host.startswith("www."):
        bare = host[4:]
    else:
        bare = host
    if host in _SHARED_HOSTING_DOMAINS or bare in _SHARED_HOSTING_DOMAINS:
        return ""
    return bare


def _normalize_url_key(url: str) -> str:
    try:
        p = urlsplit((url or "").strip())
    except ValueError:
        return ""
    host = (p.hostname or "").lower().removeprefix("www.")
    path = p.path.rstrip("/")
    return f"{host}{path}"


def is_self_or_launch_echo_hit(
    result: dict[str, Any],
    *,
    item_url: str,
    reference_date: date,
    repo_full_name: str = "",
    product_homepage: str = "",
    recent_launch_window_days: int = 5,
) -> bool:
    hit_url = str(result.get("url") or "").strip()
    if not hit_url:
        return True

    if item_url and _normalize_url_key(hit_url) == _normalize_url_key(item_url):
        return True

    if repo_full_name:
        repo_lc = repo_full_name.lower()
        hit_lc = hit_url.lower()
        if (
            f"github.com/{repo_lc}" in hit_lc
            or f"githubusercontent.com/{repo_lc}" in hit_lc
        ):
            return True

    own_hosts = {
        h
        for h in (_registrable_custom_host(item_url), _registrable_custom_host(product_homepage))
        if h
    }
    hit_custom_host = _registrable_custom_host(hit_url)
    if hit_custom_host and any(
        hit_custom_host == oh or hit_custom_host.endswith("." + oh) for oh in own_hosts
    ):
        return True

    hit_date = parse_iso_date(result.get("published_date") or result.get("published_at")) or _extract_url_date(hit_url)
    if hit_date is not None:
        age = (reference_date - hit_date).days
        if -1 <= age <= recent_launch_window_days:
            return True

    return False


def classify_search_footprint(
    *,
    term: str,
    search_query: str,
    results: list[dict[str, Any]],
    item_url: str,
    reference_date: str,
    repo_full_name: str = "",
    product_homepage: str = "",
    recent_launch_window_days: int = 5,
    max_prior_external_hits: int = 2,
) -> dict[str, Any]:
    """
    Classify search engine footprint to determine whether `term` barely existed on the web
    prior to this launch.
    """
    ref = parse_iso_date(reference_date)
    if ref is None:
        raise ValueError(f"Invalid reference_date: {reference_date!r}")

    blocked, block_reason = is_well_known_or_generic_term(term)
    if blocked:
        return {
            "passed": False,
            "reason": block_reason,
            "scarcity_level": "well_known_or_generic",
            "footprint_label": "已知常见词",
            "search_query": search_query,
            "total_raw_hits": len(results),
            "prior_external_hits": 0,
            "launch_echo_hits": 0,
            "fuzzy_irrelevant_hits": 0,
            "historical_dated_hits": 0,
            "prior_samples": [],
        }

    prior_hits: list[dict[str, str]] = []
    launch_echo = 0
    fuzzy_irrelevant = 0
    historical_dated = 0

    for raw in results or []:
        if not isinstance(raw, dict):
            continue
        if not result_mentions_term(raw, term, repo_full_name):
            fuzzy_irrelevant += 1
            continue
        if is_self_or_launch_echo_hit(
            raw,
            item_url=item_url,
            reference_date=ref,
            repo_full_name=repo_full_name,
            product_homepage=product_homepage,
            recent_launch_window_days=recent_launch_window_days,
        ):
            launch_echo += 1
            continue

        hit_url = str(raw.get("url") or "").strip()
        hit_dt = parse_iso_date(raw.get("published_date") or raw.get("published_at")) or _extract_url_date(hit_url)
        if hit_dt is not None and (ref - hit_dt).days > 14:
            historical_dated += 1

        prior_hits.append({
            "title": str(raw.get("title") or "")[:100],
            "url": hit_url[:200],
            "snippet": str(raw.get("content") or raw.get("snippet") or "")[:180],
        })

    prior_count = len(prior_hits)

    if prior_count == 0:
        return {
            "passed": True,
            "reason": "ok",
            "scarcity_level": "zero_footprint",
            "footprint_label": "全网历史 0 收录",
            "search_query": search_query,
            "total_raw_hits": len(results or []),
            "prior_external_hits": 0,
            "launch_echo_hits": launch_echo,
            "fuzzy_irrelevant_hits": fuzzy_irrelevant,
            "historical_dated_hits": 0,
            "prior_samples": [],
        }

    if prior_count <= max_prior_external_hits and historical_dated <= 1:
        return {
            "passed": True,
            "reason": "ok",
            "scarcity_level": "sparse_footprint",
            "footprint_label": f"全网仅 {prior_count} 条早期记录",
            "search_query": search_query,
            "total_raw_hits": len(results or []),
            "prior_external_hits": prior_count,
            "launch_echo_hits": launch_echo,
            "fuzzy_irrelevant_hits": fuzzy_irrelevant,
            "historical_dated_hits": historical_dated,
            "prior_samples": prior_hits[:3],
        }

    return {
        "passed": False,
        "reason": f"established_in_search:{prior_count}",
        "scarcity_level": "established_in_search",
        "footprint_label": f"全网已有 {prior_count} 条检索记录",
        "search_query": search_query,
        "total_raw_hits": len(results or []),
        "prior_external_hits": prior_count,
        "launch_echo_hits": launch_echo,
        "fuzzy_irrelevant_hits": fuzzy_irrelevant,
        "historical_dated_hits": historical_dated,
        "prior_samples": prior_hits[:3],
    }


def _clean_text(val: Any, max_chars: int) -> str:
    if not isinstance(val, str):
        return ""
    text = _MD_CLEAN_RE.sub("", val).replace("\r\n", " ").replace("\n", " ").strip()
    text = _META_FILLER_RE.sub("", text).strip()
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_chars:
        text = text[:max_chars].rstrip("，,、；; ") + "…"
    return text


def compute_composite_novelty_score(
    *,
    worthiness_score: int,
    scarcity_level: str,
    aha_index: float,
    repo_age_days: int | None = None,
) -> float:
    scarcity_bonus = 10.0 if scarcity_level == "zero_footprint" else 4.0 if scarcity_level == "sparse_footprint" else -30.0
    repo_bonus = 4.0 if (repo_age_days is not None and repo_age_days <= 3) else 2.0 if (repo_age_days is not None and repo_age_days <= 7) else 0.0
    aha_component = max(0.0, min(1.0, float(aha_index or 0.0))) * 12.0
    raw = float(worthiness_score) * 0.78 + scarcity_bonus + repo_bonus + aha_component
    return round(max(0.0, min(100.0, raw)), 1)


def sanitize_novelty_assessment(
    ai_output: Any,
    *,
    footprint: dict[str, Any],
    fallback_term: str,
    fallback_kind: str,
    aha_index: float = 0.7,
    repo_age_days: int | None = None,
    repo_created_at: str | None = None,
    min_worthiness: int = 65,
) -> dict[str, Any] | None:
    """
    Validate and normalize LLM novelty judgment against deterministic search-footprint evidence.
    Never allows an LLM positive vote to override a failed search-footprint check or well-known entity block.
    """
    if not isinstance(footprint, dict) or not footprint.get("passed"):
        return None
    if not isinstance(ai_output, dict):
        return None
    if ai_output.get("is_genuine_new_thing") is not True:
        return None

    term = _clean_text(ai_output.get("term") or fallback_term, 36)
    if not term:
        return None
    blocked, _ = is_well_known_or_generic_term(term)
    if blocked:
        return None

    kind = str(ai_output.get("novelty_kind") or fallback_kind or "new_product").strip().lower()
    if kind not in NOVELTY_KIND_LABELS:
        kind = fallback_kind if fallback_kind in NOVELTY_KIND_LABELS else "new_product"
    if repo_age_days is not None and fallback_kind == "new_repo":
        kind = "new_repo"

    try:
        worthiness = int(round(float(ai_output.get("worthiness_score", 0))))
    except (TypeError, ValueError):
        return None
    worthiness = max(0, min(100, worthiness))
    if worthiness < min_worthiness:
        return None

    one_liner = _clean_text(ai_output.get("one_liner"), 64)
    why_new = _clean_text(ai_output.get("why_new"), 160)
    if len(one_liner) < 10 or len(why_new) < 20:
        return None

    scarcity_level = str(footprint.get("scarcity_level") or "sparse_footprint")
    composite = compute_composite_novelty_score(
        worthiness_score=worthiness,
        scarcity_level=scarcity_level,
        aha_index=aha_index,
        repo_age_days=repo_age_days,
    )

    payload: dict[str, Any] = {
        "is_verified_new_thing": True,
        "is_daily_new_thing": False,
        "novelty_kind": kind,
        "kind_label": NOVELTY_KIND_LABELS[kind],
        "term": term,
        "one_liner": one_liner,
        "why_new": why_new,
        "worthiness_score": worthiness,
        "novelty_score": composite,
        "search_query": str(footprint.get("search_query") or f'"{term}"'),
        "scarcity_level": scarcity_level,
        "footprint_label": str(footprint.get("footprint_label") or "全网近零检索"),
        "prior_external_hits": int(footprint.get("prior_external_hits") or 0),
        "launch_echo_hits": int(footprint.get("launch_echo_hits") or 0),
        "total_raw_hits": int(footprint.get("total_raw_hits") or 0),
    }
    if repo_age_days is not None:
        payload["repo_age_days"] = int(repo_age_days)
    if repo_created_at:
        payload["repo_created_at"] = str(repo_created_at)
    return payload


def is_daily_new_thing_row(row: dict[str, Any]) -> bool:
    extra = _parse_dict(row.get("extra"))
    if extra.get("daily_new_thing") is True:
        return True
    enrichment = _parse_dict(extra.get("enrichment"))
    novelty = _parse_dict(enrichment.get("novelty"))
    return novelty.get("is_daily_new_thing") is True


def pin_daily_new_thing_first(display_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Ensure the verified 今日新东西 winner is pinned to rank = 1 (first item of the edition),
    preserving relative rank order of all remaining rows.
    """
    if not display_rows:
        return []

    pinned: list[dict[str, Any]] = []
    rest: list[dict[str, Any]] = []
    for row in display_rows:
        if not pinned and is_daily_new_thing_row(row):
            pinned.append(row)
        else:
            # Ensure at most one item carries daily_new_thing=True per edition
            if is_daily_new_thing_row(row):
                extra = dict(_parse_dict(row.get("extra")))
                extra.pop("daily_new_thing", None)
                enrichment = dict(_parse_dict(extra.get("enrichment")))
                if isinstance(enrichment.get("novelty"), dict):
                    nov = dict(enrichment["novelty"])
                    nov["is_daily_new_thing"] = False
                    enrichment["novelty"] = nov
                    extra["enrichment"] = enrichment
                row["extra"] = extra
            rest.append(row)

    ordered = pinned + rest
    for idx, row in enumerate(ordered, start=1):
        row["rank"] = idx
    return ordered

