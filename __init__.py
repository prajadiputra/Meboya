"""Meboya — questioning everything. Thinking layer for Hermes Agent."""
from __future__ import annotations
import json, logging, os, random, re
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# ── Memory Backend Detection ──
# Priority: Hindsight (active provider) > Mnemosyne > None
# Auto-detect active memory provider from Hermes config

HINDSIGHT_AVAILABLE = False
HINDSIGHT_CLIENT = None
HINDSIGHT_BANK = "hermes"

MNEMOSYNE_AVAILABLE = False
_mnemosyne = None

def _init_hindsight():
    """Initialize Hindsight client from ~/.hermes/hindsight/config.json"""
    global HINDSIGHT_AVAILABLE, HINDSIGHT_CLIENT, HINDSIGHT_BANK
    try:
        from hindsight_client import Hindsight
        import json as json_mod
        from pathlib import Path
        
        # Try to load config from multiple locations
        config_paths = [
            Path(os.environ.get('HERMES_HOME', os.path.expanduser('~/.hermes'))) / "hindsight" / "config.json",
            Path.home() / ".hindsight" / "config.json",
        ]
        
        cfg = {}
        for config_path in config_paths:
            if config_path.exists():
                try:
                    with open(config_path, encoding="utf-8") as f:
                        cfg = json_mod.load(f)
                    break
                except Exception:
                    continue
        
        api_url = cfg.get("api_url", "https://mem.gtnk.my.id")
        api_key = cfg.get("api_key", "")
        bank = cfg.get("bank_id", "hermes")
        HINDSIGHT_BANK = bank
        
        # Only create client if we have a real API key (not a redacted placeholder)
        if api_key and not api_key.startswith("«redacted:"):
            HINDSIGHT_CLIENT = Hindsight(
                base_url=api_url,
                api_key=api_key,
                timeout=cfg.get("timeout", 180)
            )
            HINDSIGHT_AVAILABLE = True
            logger.info("meboya: Hindsight client initialized (bank=%s)", bank)
        else:
            logger.debug("meboya: Hindsight config found but no valid api_key")
    except ImportError:
        logger.debug("meboya: hindsight_client not installed")
    except Exception as e:
        logger.debug("meboya: Hindsight init error: %s", e)

def _init_mnemosyne():
    """Initialize Mnemosyne client"""
    global MNEMOSYNE_AVAILABLE, _mnemosyne
    try:
        from mnemosyne import Mnemosyne
        _mnemosyne = Mnemosyne()
        MNEMOSYNE_AVAILABLE = True
        logger.info("meboya: Mnemosyne connected")
    except Exception:
        pass

# Initialize memory backends
_init_hindsight()
_init_mnemosyne()

# ── Memory Functions (Multi-backend) ──

def _get_active_memory_name():
    """Return name of active memory backend"""
    if HINDSIGHT_AVAILABLE:
        return "hindsight"
    if MNEMOSYNE_AVAILABLE:
        return "mnemosyne"
    return "none"

def _remember(c, im=0.7, s="meboya", md=None):
    """Store to active memory backend. Priority: Hindsight > Mnemosyne"""
    # Try Hindsight first
    if HINDSIGHT_AVAILABLE and HINDSIGHT_CLIENT:
        try:
            meta = {str(k): str(v) for k, v in (md or {}).items()}  # API wants dict[str,str]
            result = HINDSIGHT_CLIENT.retain(
                content=c,
                bank_id=HINDSIGHT_BANK,
                metadata=meta,
                tags=[s] if isinstance(s, str) else list(s) if s else []
            )
            logger.debug("meboya: Hindsight retain successful")
            return result
        except Exception as e:
            logger.debug("meboya: Hindsight retain failed: %s", e)
    
    # Fallback to Mnemosyne
    if MNEMOSYNE_AVAILABLE:
        try:
            return _mnemosyne.remember(content=c, importance=im, source=s, metadata=md or {})
        except Exception as e:
            logger.debug("meboya: Mnemosyne remember failed: %s", e)
    
    # No backend available
    return None

def _recall(q, k=3):
    """Recall from active memory backend. Priority: Hindsight > Mnemosyne"""
    # Try Hindsight first
    if HINDSIGHT_AVAILABLE and HINDSIGHT_CLIENT:
        try:
            result = HINDSIGHT_CLIENT.recall(
                query=q,
                bank_id=HINDSIGHT_BANK,
                budget="mid",
                max_tokens=2000
            )
            if result and hasattr(result, 'results'):
                # Convert to Mnemosyne-compatible format for backward compatibility
                return [
                    {
                        "content": r.text,
                        "metadata": r.metadata or {},
                        "score": getattr(r, 'score', 0)
                    }
                    for r in (result.results or [])[:k]
                ]
            return []
        except Exception as e:
            logger.debug("meboya: Hindsight recall failed: %s", e)
    
    # Fallback to Mnemosyne
    if MNEMOSYNE_AVAILABLE:
        try:
            results = _mnemosyne.recall(q, top_k=k) or []
            return results
        except Exception as e:
            logger.debug("meboya: Mnemosyne recall failed: %s", e)
    
    # No backend available
    return []


def _detect_complexity(t):
    l=sum(k in t.lower() for k in("simple","trivial","what is","who is","define"))
    h=sum(k in t.lower() for k in("deploy","architecture","migrate","security","cost","scale"))
    if h>=2: return ("high",min(80+h*5,99))
    if l>=2: return ("low",min(20+l*5,40))
    return ("medium",50)

def monte_carlo_simulate(scenarios, iterations=10000, seed=None):
    if not scenarios: return {"winner":"none","error":"no scenarios"}
    iters=max(1000,min(iterations,50000)); lbs=[s[0] for s in scenarios]
    wts=[max(s[1],0.01) for s in scenarios]; probs=[w/sum(wts) for w in wts]
    rng=random.Random(seed) if seed else random.Random()
    cnt=[0]*len(lbs)
    for _ in range(iters):
        v=rng.random(); a=0.0; hit=False
        for x,p in enumerate(probs):
            a+=p
            if v<=a:
                cnt[x]+=1; hit=True; break
        if not hit: cnt[-1]+=1
    fin=[c/iters for c in cnt]
    idx=sorted(enumerate(fin),key=lambda x:-x[1])
    return {"probabilities":{lbs[i]:round(fin[i],4) for i in range(len(lbs))},
            "winner":lbs[idx[0][0]],"confidence":round(idx[0][1]-(idx[1][1] if len(idx)>1 else 0),4),
            "iterations":iters}

# ── GUARDRAIL: fact verification discipline ──
VERIFY_RULE = ("CRITICAL RULE: NO ASSUMPTIONS. Every [WHITE] fact MUST be supported by "
               "verified data: documentation, tool output, DB query, or direct observation. "
               "NEVER infer meaning of prefixes/names/terms from pattern-matching or memory. "
               "If uncertain, state '🔍 unknown — needs verification' — do not guess.")

# ── INSTRUCTION (DOGA-style) ──
INSTRUCTION = ("Put [WHITE] facts, [BLACK] risks, [YELLOW] benefits, [GREEN] alternatives, "
               "and [BLUE] synthesis inside <world_model>...</world_model>, then output:\n"
               "[DECISION]\n- Decision:\n- Key Reason:\n- Risk Accepted:\n- Action:\n"
               "After [DECISION], ask one natural follow-up question.\n\n"
               f"{VERIFY_RULE}")

CRITICAL_INSTRUCTION = ("Put [WHITE] facts (VERIFIED ONLY — see rule below), [BLACK] risks with ├ CRITICAL: pushback, "
                        "[RED] gut reaction, "
                        "[YELLOW] benefits, [GREEN] alternatives with ├ CRITICAL: pushback, and [BLUE] synthesis "
                        "with ├ CRITICAL: pushback inside <world_model>...</world_model>, then output:\n"
                        "[DECISION]\n- Decision:\n- Key Reason:\n- Risk Accepted:\n- Action:\n"
                        "After [DECISION], ask one natural follow-up question.\n\n"
                        f"{VERIFY_RULE}")

# ── SOCRATIC ENHANCEMENT (core question bank, deterministic injection) ──
# Self-contained: question files ship inside plugin at socratic/questions/core/.
# Unlike Socratic SKILL.md, no LLM tool-load round-trip required.
SOCRATIC_DIR = os.path.join(os.path.dirname(__file__), "socratic", "questions", "core")
SOCRATIC_ENABLED = True
# signal word -> domain file (mirrors upstream SKILL.md signal table). "or" = any word.
SOCRATIC_DOMAINS = [
    ("ui|page|component|dashboard|form|frontend",        "01-frontend"),
    ("service|endpoint|job|queue|backend|business logic", "02-backend"),
    ("database|schema|storage|persistence|migration|cache","03-data"),
    ("api|sdk|webhook|connector|integration|oauth",       "04-api"),
    ("authentication|auth|accounts|payments|secrets|public",   "05-security"),
    ("deploy|ci/cd|container|cloud|scaling|kubernetes|k8s|istio|httproute|eks|cluster|vpc|helm", "06-infra"),
    ("production|unattended|cron|monitor|observability|rollback","08-observability"),
    ("ai|llm|agent|prompt|model|rag",                     "09-ai-llm"),
    ("mobile|ios|android|offline|pwa",                    "10-mobile"),
    ("workflow|onboarding|cli|ux",                        "11-product-ux"),
    ("scale|latency|traffic|cost|token",                  "12-cost-performance"),
    ("regulated|pii|health|finance|minors|license",       "13-compliance"),
    ("maintained|long-lived|team|legacy",                 "14-team-maintenance"),
]
# trigger words = request signals a build/design/review task (vs plain chat)
SOCRATIC_TRIGGERS = ("build", "design", "scaffold", "architect", "plan", "create",
                     "implement", "migrate", "migration", "migrasi", "review", "poke holes",
                     "what am i missing", "what is missing", "bikin", "bangun",
                     "buatkan", "convert", "apa yang perlu", "apa saja yang perlu",
                     "tinjau", "audit", "rencana")
SOCRATIC_BASE = ("00-requirements", "07-testing")  # always included

_socratic_cache = {}

def _socratic_read(dom):
    """Read a core question file (cached); return '' if missing/failed.

    fix#12: only cache SUCCESS; failures retry next turn (no permanent "" cache).
    """
    key = (SOCRATIC_DIR, dom)
    if key in _socratic_cache:
        return _socratic_cache[key]
    try:
        with open(os.path.join(SOCRATIC_DIR, dom + ".md"), encoding="utf-8") as f:
            content = f.read()
        _socratic_cache[key] = content
        return content
    except Exception as e:
        logger.debug("socratic read %s:%s", dom, e)
        return ""

def _word_in(text, word):
    """Word-boundary match: 'plan' not in 'explanation'; 'ui' not in 'quick'."""
    return re.search(r"(?<![a-z0-9])" + re.escape(word.lower()) + r"(?![a-z0-9])", text) is not None

def _socratic_injection(msg):
    if not SOCRATIC_ENABLED or not msg:
        return None
    m = msg.lower()
    if not any(_word_in(m, t) for t in SOCRATIC_TRIGGERS):
        return None
    doms = list(SOCRATIC_BASE)
    for sig, dom in SOCRATIC_DOMAINS:
        if any(_word_in(m, w) for w in sig.split("|") if w.strip()):
            doms.append(dom)
    body = "\n\n".join(x for x in (_socratic_read(d) for d in dict.fromkeys(doms)) if x)
    if not body:
        return None
    # fix#11: contract placement adapts to depth — depth<2 has no hat panel
    if _state.depth < 2 or not _state.hats_enabled:
        placement = ("MANDATORY — you MUST write the contract below INSIDE <world_model>, "
                     "BEFORE [DECISION]. It is required output, not optional.")
    else:
        placement = ("MANDATORY — you MUST write the contract below INSIDE <world_model>, after the "
                     "hat panel and BEFORE [DECISION]. It is required output, not optional.")
    return ("\n\n---MEBOYA/SOCRATIC: A build/design task detected. Self-answer these "
            "engineering questions (loaded for you, no tool call needed), then fold the "
            "answers into your decision. Do not output raw questions. Cover, per domain: "
            "requirements, assumptions (flag defaults), material risks, and how you will "
            "verify. "
            + placement + " Keep it "
            "compact — exact labels, one dense line each, no prose:\n"
            "- Domains considered: <comma-separated>\n"
            "- Self-answered: <what you resolved yourself>\n"
            "- Assumed (flag if wrong): <defaults you assumed — flag explicitly>\n"
            "- Open questions for you (0-3): <what still needs the user>\n"
            "- Top risks: <top 2-3>\n"
            "- Plan: <next step>\n"
            "If you skip the contract, you fail the task. Domain files loaded:\n" +
            "\n".join("- " + d for d in doms) + "\n\n" + body)

# Platform surfaces where the de Bono hats panel is DESIRED.
# Verified from Hermes gateway session tagging (gateway/config.py Platform,
# tui_gateway/server.py `_resolve_session_platform`, apps/desktop session-source.ts):
#   - "cli", "tui", "acp", "desktop"  → interactive coding / terminal / desktop chat
#   - "" (empty)                     → CLI fallback when no session env is bound (oneshot)
# Everything else: telegram, discord, whatsapp, slack, api_server, cron, subagent, ...
# → panel auto-HIDDEN from the output (transform_llm_output strips it).
# Reasoning + injection still run on every surface; the plugin stays enabled
# everywhere; telemetry (`_on_post_llm_call`) and `/meboya` keep working.
HATS_PLATFORMS = frozenset({"cli", "tui", "acp", "desktop", ""})


def _is_hats_surface(platform=""):
    """True on surfaces where the user reads the hats panel directly.

    Interactive local surfaces (cli/tui/acp/desktop) show the panel; empty
    platform (CLI oneshot) also shows. Messaging platforms (telegram, ...),
    cron, subagents → False: panel auto-hidden from the OUTPUT (reasoning
    still runs — the injection happens in pre_llm_call regardless).
    """
    p = str(platform or "").strip().lower()
    if p not in HATS_PLATFORMS:
        return False
    return True


# ── STATE ──
class _State:
    enabled=True; depth=3; last_msg=""; complexity="medium"; critical=True
    hats_enabled=True; auto_depth=True; max_recursion=3; show_mode=False
    rd_calls=0; rd_ignored=0; hard_break=False; mc_iters=10000
    soc_triggered=0; soc_contract=0; soc_tokens_in=0
    last_raw_response=""
_state = _State()

# ── HOOKS ──
def _format_show_hide(response_text="", force_hide=False):
    """DOGA-style: strip thinking panel when hide; keep [DECISION] + follow-up.

    Primary path: strip closed <world_model>...</world_model>.
    Fallback: if model emits [WHITE]...[BLUE] outside tags, keep from [DECISION] onward;
    if [DECISION] is missing entirely, drop the hat block and keep trailing text.
    """
    if not response_text or (_state.show_mode and not force_hide):
        return response_text
    import re
    cleaned = re.sub(r"<world_model>.*?</world_model>", "", response_text, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r"</?world_model>\s*", "", cleaned, flags=re.IGNORECASE).strip()
    hat_tags = ("[WHITE]", "[BLACK]", "[RED]", "[YELLOW]", "[GREEN]", "[BLUE]")
    # fix#5b: match hats even when bulleted/- prefixed, and CRITICAL continuation lines
    def _is_hat_line(ln):
        s = ln.lstrip()
        return any(s.startswith(t) for t in hat_tags) or s.startswith("├ CRITICAL") or (
            any(t in s for t in hat_tags) and (s.startswith("-") or s.startswith("*") or s.startswith("•"))
        )
    if any(t in cleaned for t in hat_tags) or any(_is_hat_line(l) for l in cleaned.splitlines()):
        m = re.search(r"(?m)^\[DECISION\]", cleaned)
        if m:
            cleaned = cleaned[m.start():].strip()
        else:
            # no DECISION marker — drop the hat block (up to the last hat line),
            # keep whatever follows (conclusion / follow-up)
            lines = cleaned.splitlines()
            last_hat = -1
            for i, ln in enumerate(lines):
                if _is_hat_line(ln):
                    last_hat = i
            if last_hat >= 0:
                cleaned = "\n".join(lines[last_hat + 1:]).strip()
    # fix#5c: never return raw when hide emptied everything (avoid panel leak)
    return cleaned


def _on_pre_llm_call(user_message="", is_first_turn=False, **_):
    # NOTE: no platform gate here — Meboya reasoning runs on EVERY surface
    # (messaging platforms included). Whether the user SEES the panel is
    # decided in _on_transform_llm_output (auto-hide off interactive
    # surfaces), not by skipping the injection.
    if not _state.enabled: return None
    _state.last_msg = user_message
    if len(user_message.strip()) < 5 and not is_first_turn: return None
    # Depth-gated guide selection (fix: depth was ignored)
    depth = _state.depth
    if not _state.hats_enabled or depth < 2:
        guide = ("Put concise analysis inside <world_model>...</world_model>, then output:\n"
                 "[DECISION]\n- Decision:\n- Key Reason:\n- Risk Accepted:\n- Action:\n"
                 "Ask one natural follow-up question after [DECISION].")
    else:
        guide = CRITICAL_INSTRUCTION if _state.critical else INSTRUCTION
    c,_ = _detect_complexity(user_message); _state.complexity = c
    _state.hard_break = False
    injection = f"\n\n---MEBOYA: {guide}"
    # depth >= 3: hint model may use reason_deeper tool
    if depth >= 3:
        injection += ("\n(You have the reason_deeper tool available — use it for self-critique "
                      "when the decision carries real risk.)")
    # Memory recall goes to system context, NOT user message injection
    # (prevents PAST: text leaking into [DECISION] Action field)
    soc = _socratic_injection(user_message)
    if soc:
        injection += soc
    return injection

def _on_post_llm_call(response_text="", **_):
    if not _state.enabled: return
    if _state.last_msg:
        c,_=_detect_complexity(_state.last_msg)
        _remember(_state.last_msg,0.7,md={"complexity":c,"depth":_state.depth})
        # ── SOCRATIC effectiveness telemetry ──
        # fix#13: check contract on raw (pre-transform) text, not post-strip
        raw = _state.last_raw_response
        injected = bool(_socratic_injection(_state.last_msg))
        if injected:
            _state.soc_triggered += 1
            contract_out = any(k in (raw or "") for k in
                               ("Domains considered", "Self-answered", "Assumed (flag if wrong)",
                                "Open questions", "Top risks", "Plan:"))
            _state.soc_contract += 1 if contract_out else 0
            _state.soc_tokens_in += len(_socratic_injection(_state.last_msg)) // 4
            _state.last_raw_response = ""  # consume
            logger.info("socratic: triggered=%s contract=%s", _state.soc_triggered, contract_out)
    # Hard-break: track ONLY consecutive turns where reason_deeper was available
    # and the model chose not to call it. Reset per-turn when it IS called.
    if _state.rd_calls > 0 and response_text:
        if "reason_deeper" in response_text:
            _state.rd_ignored = 0  # tool was used — reset streak
        else:
            _state.rd_ignored += 1
            if _state.rd_ignored >= 3:
                _state.hard_break = True
                logger.warning("meboya: HARD BREAK")

def _on_transform_llm_output(response_text="", platform="", **_):
    """DOGA-style: strip <world_model> when hide; reasoning stays intact upstream.

    Platform-aware auto-hide (v2.7.8): on interactive surfaces (CLI/TUI/
    desktop/ACP) the panel renders per `_state.show_mode` — Show: ON by
    default. On messaging surfaces (telegram/discord/whatsapp/...) and
    non-interactive substrates (cron/subagent), the panel is ALWAYS hidden
    regardless of show_mode: Meboya reasoning still runs (injection was not
    skipped), only the presentation is stripped. `/meboya show` forces it
    back on even there.

    fix#13: stash the ORIGINAL (pre-strip) text so post_llm_call telemetry
    can detect the socratic contract even after hide-mode stripped it.
    """
    _state.last_raw_response = response_text or ""
    # Non-interactive / messaging surface → ALWAYS hide the panel from the
    # output, regardless of show_mode. (Meboya reasoning already ran; this
    # only strips presentation.) /meboya show forces it back on.
    if not _is_hats_surface(platform):
        return _format_show_hide(response_text, force_hide=True)
    return _format_show_hide(response_text)

# ── reason_deeper ──
def reason_deeper(level=2, focus="black hat", scenarios=None, **_):
    if _state.hard_break: return "[HARD BREAK] reason_deeper blocked."
    _state.rd_calls += 1
    _state.rd_ignored = 0  # fix#4: tool actually used — reset skip streak here (not just via text match)
    q={"black hat":"Worst-case missed?","green hat":"What dismissed too quickly?",
       "red hat":"Gut reservation?","blue hat":"Framework sound?"}.get(focus,"What missed?")
    # fix#8: enforce max_recursion — clamp level so the setting has real effect
    level = max(1, min(int(level or 2), _state.max_recursion))
    mc=""
    if scenarios:
        try:
            # fix#6b: accept either JSON string OR already-parsed list; coerce float
            if isinstance(scenarios, str):
                p = json.loads(scenarios)
            else:
                p = scenarios
            pairs = []
            for s in p:
                label = s[0]
                weight = float(s[1]) if not isinstance(s[1], bool) else (1.0 if s[1] else 0.0)
                pairs.append((str(label), weight))
            if pairs and all(isinstance(s, (list, tuple)) and len(s) == 2 for s in p):
                r = monte_carlo_simulate(pairs, _state.mc_iters * level)
                mc = f"\nMC({r['iterations']}): Winner={r['winner']}, conf={r['confidence']:.1%}"
        except Exception:
            pass
    return f"[reason_deeper {focus}]\n{q}{mc}\n[end]"

# ── COMMAND ──
def _cmd(a="", **_):
    global SOCRATIC_ENABLED
    a=a.strip().lower() if a else ""
    if a=="on": _state.enabled=True; return "ON"
    if a=="off": _state.enabled=False; return "OFF"
    if a=="status":
        mode = "auto" if _state.auto_depth else "manual"
        memory_backend = _get_active_memory_name()
        return (f"Meboya v2.8.0\n"
                f"  Enabled: {_state.enabled}\n"
                f"  Mode: {mode}\n"
                f"  Depth: {_state.depth} (1=concise, 2=hats, 3=hats+reason_deeper)\n"
                f"  Hats: {'ON' if _state.hats_enabled else 'OFF'}\n"
                f"  Show: {'ON' if _state.show_mode else 'OFF (panel hidden)'}\n"
                f"  Critical: {'ON' if _state.critical else 'OFF'}\n"
                f"  Memory Backend: {memory_backend}\n"
                f"    Hindsight: {'Y' if HINDSIGHT_AVAILABLE else 'N'}\n"
                f"    Mnemosyne: {'Y' if MNEMOSYNE_AVAILABLE else 'N'}\n"
                f"  MC iters: {_state.mc_iters:,}\n"
                f"  Max recursion: {_state.max_recursion}\n"
                f"  reason_deeper: {_state.rd_calls} calls, {_state.rd_ignored} ignored\n"
                f"  Hard-break: {'ON' if _state.hard_break else 'OFF'}\n"
                f"  Socratic: {'ON' if SOCRATIC_ENABLED else 'OFF'}\n"
                f"    triggered: {_state.soc_triggered} turns\n"
                f"    contract emitted: {_state.soc_contract}/{_state.soc_triggered} ({(_state.soc_contract*100//_state.soc_triggered) if _state.soc_triggered else 0}%)\n"
                f"    tokens injected: ~{_state.soc_tokens_in:,}")
    if a=="auto": _state.auto_depth=True; return "auto (depth auto-selected per query)"
    if a.startswith("manual"):
        try:
            lvl=a.split()[1].lower()
            m={"low":1,"medium":2,"high":3}
            if lvl in m: _state.auto_depth=False; _state.depth=m[lvl]; return f"manual {lvl} (depth={m[lvl]})"
        except: pass
        return "manual low|medium|high"
    if a.startswith("depth"):
        try: d=int(a.split()[1]); assert 1<=d<=3; _state.depth=d; _state.auto_depth=False; return f"depth {d}"
        except: return "depth 1|2|3"
    if a=="hats on": _state.hats_enabled=True; return "hats ON"
    if a=="hats off": _state.hats_enabled=False; return "hats OFF"
    if a=="show": _state.show_mode=True; return "show (simulation panel ON)"
    if a=="hide": _state.show_mode=False; return "hide (simulation panel OFF)"
    if a=="critical on": _state.critical=True; return "critical ON"
    if a=="critical off": _state.critical=False; return "critical OFF"
    if a=="hard-break on": _state.hard_break=True; return "hard-break ON"
    if a=="hard-break off": _state.hard_break=False; return "hard-break OFF"
    if a.startswith("max_recursion"):
        try: r=int(a.split()[1]); assert 1<=r<=5; _state.max_recursion=r; return f"max_recursion {r}"
        except: return "max_recursion 1-5"
    if a.startswith("mc"):
        try: i=int(a.split()[1]); assert 1000<=i<=50000; _state.mc_iters=i; return f"mc {i}"
        except: return "mc 1000-50000"
    if a.startswith("socratic"):
        if a == "socratic on": SOCRATIC_ENABLED = True; return "Socratic ON"
        if a == "socratic off": SOCRATIC_ENABLED = False; return "Socratic OFF"
        if a == "socratic":
            return ("Socratic enhancement: on|off  "
                    f"(currently {'ON' if SOCRATIC_ENABLED else 'OFF'})")
        return "socratic: on|off"
    if a=="memory on": return "memory: auto-detected from Hermes config"
    if a=="memory off": return "memory: auto-detected from Hermes config"
    if a=="reset": _state.rd_calls=_state.rd_ignored=0; _state.hard_break=False; return "reset"
    if a=="recall":
        e=_recall(_state.last_msg or "recent",3)
        return "Past:\n"+"\n".join(f"[{x.get('metadata',{}).get('goal_type',x.get('source','?'))}] {x.get('content','')[:80]}" for x in e) if e else "empty"
    if a=="memory":
        backend = _get_active_memory_name()
        return f"Active memory backend: {backend}"
    return "meboya: on|off|status|auto|manual|depth|hats|show|hide|critical|memory|max_recursion|mc|socratic|hard-break|reset|recall"

def register(ctx):
    ctx.register_hook("pre_llm_call", _on_pre_llm_call)
    ctx.register_hook("post_llm_call", _on_post_llm_call)
    ctx.register_hook("transform_llm_output", _on_transform_llm_output)
    ctx.register_tool(
        name="reason_deeper", toolset="meboya",
        schema={"name":"reason_deeper",
            "description":"Self-critique with hat lens. Hard-break after 3 ignored.",
            "parameters":{"type":"object","properties":{
                "level":{"type":"integer","default":2},
                "focus":{"type":"string","enum":["black hat","green hat","red hat","blue hat"],"default":"black hat"},
                "scenarios":{"type":"string","default":""}},
            "required":[]}},
        handler=lambda a,**kw: reason_deeper(
            level=a.get("level",2), focus=a.get("focus","black hat"),
            scenarios=a.get("scenarios",None)))
    ctx.register_command(name="meboya", handler=_cmd, description="Configure Meboya")
    logger.info("meboya v2.8.0 loaded (DOGA-style + socratic enhancement + multi-memory backend)")
