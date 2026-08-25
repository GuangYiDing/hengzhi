"""自定义模型网关。协议固定为 OpenAI 兼容 Responses API（/v1/responses）。"""

from __future__ import annotations

import json
import logging
import re
import socket
import threading
import time

import httpx
from openai import OpenAI

log = logging.getLogger(__name__)

from app.config import settings
from app.schemas import Action, ModelOutput

# 全进程限流：决策、侦察、复盘不要叠打网关。长推理一次只走一路。
_LLM_SLOTS = threading.Semaphore(1)
_http: httpx.Client | None = None
_oa: OpenAI | None = None
_oa_key: tuple[str, str] | None = None


class LLMError(RuntimeError):
    """模型调用或解析失败。"""


def parse_output(text: str) -> ModelOutput:
    """从模型原文抽出 JSON。先整段，再抓第一个大括号块。"""
    raw = (text or "").strip()
    for candidate in (raw, _extract_json(raw)):
        if not candidate:
            continue
        try:
            data = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict):
            continue
        actions = []
        for item in data.get("actions") or []:
            if not isinstance(item, dict):
                continue
            typ = str(item.get("type") or "hold")
            if typ not in {"hold", "open", "close", "update_exits"}:
                continue
            actions.append(Action.model_validate({**item, "type": typ}))
        probe = []
        for x in data.get("probe") or []:
            s = str(x or "").upper().strip()
            if s.endswith("PERP"):
                s = s[:-4]
            if s and not s.endswith("USDT"):
                s += "USDT"
            if s:
                probe.append(s)
        from app.book import parse_book

        return ModelOutput(
            thought=str(data.get("thought") or ""),
            book=parse_book(data.get("book")),
            actions=actions,
            memory_ops=list(data.get("memory_ops") or []),
            universe_ops=list(data.get("universe_ops") or []),
            probe=probe,
        )
    raise LLMError("无法解析 JSON")


def _extract_json(text: str) -> str:
    """提取第一对花括号。"""
    m = re.search(r"\{.*\}", text, re.S)
    return m.group(0) if m else ""


EFFORTS = ("low", "medium", "high", "xhigh")
_EFFORT_ALIAS = {
    "none": "low",
    "minimal": "low",
    "min": "low",
    "max": "xhigh",
    "extra": "xhigh",
    "extrahigh": "xhigh",
    "extra-high": "xhigh",
    "extra_high": "xhigh",
}
# high 实测能到 4 分钟；180s 会把还在想的请求判成断线。
_TIMEOUT_MS = {"low": 90, "medium": 180, "high": 320, "xhigh": 360}
# 重试别连打三次同样的大包；第二次起改用压缩提示。
_RETRY_SLEEP = (1.5, 6.0)


def normalize_effort(raw: str | None) -> str:
    """推理等级：low / medium / high / xhigh。"""
    key = re.sub(r"[^a-z]", "", (raw or settings.llm_reasoning_effort or "high").strip().lower())
    if key in _EFFORT_ALIAS:
        key = _EFFORT_ALIAS[key]
    return key if key in EFFORTS else "high"


def effort_timeout(effort: str | None = None) -> float:
    """高等级推理更慢，超时跟着加。"""
    return float(_TIMEOUT_MS.get(normalize_effort(effort), 180))


def is_transient(exc: BaseException) -> bool:
    """断线、超时、限流、网关 5xx 可以重试。"""
    code = getattr(exc, "status_code", None)
    if code in {408, 409, 425, 429, 500, 502, 503, 504}:
        return True
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    keys = (
        "connection error",
        "connecterror",
        "timeout",
        "timed out",
        "temporarily",
        "reset by peer",
        "remote disconnected",
        "server disconnected",
        "ssl",
        "429",
        "rate limit",
        "503",
        "502",
        "504",
        "overloaded",
        "service unavailable",
    )
    if any(k in name for k in ("connection", "timeout", "ratelimit", "internal", "unavailable", "apiconnection")):
        return True
    return any(k in msg for k in keys)


def format_llm_fail(exc: BaseException) -> str:
    """网关原文收成一句中文，方便看板展示。"""
    low = str(exc).lower()
    if any(
        k in low
        for k in (
            "context_length",
            "context length",
            "maximum context",
            "too many tokens",
            "token limit",
            "413",
            "payload too large",
            "request entity too large",
            "request too large",
        )
    ):
        return "本轮提示词过长，网关拒收。行情块已自动压缩，下一轮会再问。"
    if "503" in low or "temporarily unavailable" in low or "overloaded" in low or "service unavailable" in low:
        return "模型网关暂时过载（503）。设置里短测试通过也常见：决策请求更重。稍后自动再试。"
    if "429" in low or "rate limit" in low:
        return "模型网关限流（429），已重试仍失败。稍后自动再试。"
    if "502" in low or "504" in low or "bad gateway" in low:
        return "模型网关网关错误（502/504），已重试仍失败。稍后自动再试。"
    if "timeout" in low or "timed out" in low:
        return "模型网关超时，已重试仍失败。决策比连通测试更重，稍后自动再试。"
    if "connection" in low:
        return "模型网关把长推理掐断了，已重试仍失败。设置里短测试过关也常见：决策要想几分钟，中间没数据包，代理会断连。不是密钥错，也不是提示词超长。"
    return f"模型调用失败: {exc}"


def reset_client() -> None:
    """密钥或网关改了之后丢掉旧连接。"""
    global _http, _oa, _oa_key
    _oa = None
    _oa_key = None
    if _http is not None:
        try:
            _http.close()
        except Exception:
            pass
        _http = None


def _tcp_keepalive() -> list[tuple[int, int, int]]:
    """空闲约 20 秒就探活，避免 NAT 先把 TCP 收掉。nginx 读超时仍靠流式字节。"""
    opts = [(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)]
    idle = getattr(socket, "TCP_KEEPIDLE", None) or getattr(socket, "TCP_KEEPALIVE", None)
    if idle is not None:
        opts.append((socket.IPPROTO_TCP, idle, 20))
    if hasattr(socket, "TCP_KEEPINTVL"):
        opts.append((socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 10))
    if hasattr(socket, "TCP_KEEPCNT"):
        opts.append((socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 8))
    return opts


def _new_http(*, connections: int = 2) -> httpx.Client:
    """决策/短测共用的超时和探活。"""
    return httpx.Client(
        timeout=httpx.Timeout(connect=20.0, read=360.0, write=60.0, pool=20.0),
        limits=httpx.Limits(max_connections=connections, max_keepalive_connections=0),
        headers={"User-Agent": "Hengzhi/1.0"},
        transport=httpx.HTTPTransport(retries=0, socket_options=_tcp_keepalive()),
    )


def _http_client() -> httpx.Client:
    """设置页短测试用的连接；决策走 _open_client，避免互相掐。"""
    global _http
    if _http is None:
        _http = _new_http(connections=4)
    return _http


def _client() -> OpenAI:
    """复用同一客户端（设置改密钥时 reset）。"""
    global _oa, _oa_key
    if not settings.llm_api_key:
        raise LLMError("未配置模型 API Key（设置里填写）")
    base = (settings.llm_base_url or "").rstrip("/")
    if not base:
        raise LLMError("未配置模型 Base URL")
    key = (settings.llm_api_key, base)
    if _oa is None or _oa_key != key:
        kw = {"api_key": settings.llm_api_key, "base_url": base}
        try:
            _oa = OpenAI(**kw, http_client=_http_client(), max_retries=0)
        except TypeError:
            _oa = OpenAI(**kw)
        _oa_key = key
    return _oa


def _open_client() -> tuple[OpenAI, httpx.Client]:
    """每次决策新建连接。共享长连接在长推理时会被对端或本侧重试掐断。"""
    if not settings.llm_api_key:
        raise LLMError("未配置模型 API Key（设置里填写）")
    base = (settings.llm_base_url or "").rstrip("/")
    if not base:
        raise LLMError("未配置模型 Base URL")
    http = _new_http()
    kw = {"api_key": settings.llm_api_key, "base_url": base, "http_client": http, "max_retries": 0}
    try:
        return OpenAI(**kw), http
    except TypeError:
        return OpenAI(api_key=settings.llm_api_key, base_url=base), http


def _output_text(resp) -> str:
    """从 Responses 对象取出文本。"""
    text = getattr(resp, "output_text", None)
    if text:
        return str(text)
    chunks: list[str] = []
    for item in getattr(resp, "output", None) or []:
        for c in getattr(item, "content", None) or []:
            t = getattr(c, "text", None)
            if t:
                chunks.append(str(t))
    if chunks:
        return "".join(chunks)
    raise LLMError("Responses 无文本输出")


def _unsupported(exc: BaseException, *needles: str) -> bool:
    """网关或 SDK 不认某个参数（stream / background 等）。"""
    if isinstance(exc, TypeError):
        return True
    code = getattr(exc, "status_code", None)
    if code not in {400, 404, 405, 422}:
        return False
    msg = str(exc).lower()
    return any(n in msg for n in needles)


def _idle_cut(exc: BaseException) -> bool:
    """长推理中间没字节，代理把 TCP 掐了。"""
    msg = str(exc).lower()
    return any(
        k in msg
        for k in (
            "connection error",
            "connecterror",
            "reset by peer",
            "remote disconnected",
            "server disconnected",
            "connection reset",
            "broken pipe",
        )
    )


def _call_variants(fn, payload: dict, timeout: float, level: str, extra: dict | None = None):
    """兼容不同网关认不认 reasoning / json_object。"""
    extra = extra or {}
    variants = (
        {
            **payload,
            **extra,
            "extra_body": {"reasoning_effort": level},
            "text": {"format": {"type": "json_object"}},
            "timeout": timeout,
        },
        {**payload, **extra, "timeout": timeout},
        {**{k: v for k, v in payload.items() if k != "reasoning"}, **extra, "timeout": timeout},
    )
    last: Exception | None = None
    for kw in variants:
        try:
            return fn(**kw)
        except TypeError as exc:
            last = exc
            continue
    raise last or TypeError("Responses 参数不兼容")


def _event_delta(ev) -> str:
    typ = getattr(ev, "type", "") or ""
    if typ == "response.output_text.delta":
        return str(getattr(ev, "delta", None) or "")
    return ""


def _consume_any(resp) -> str:
    """非流式对象，或 create(stream=True) 的事件流。"""
    text = getattr(resp, "output_text", None)
    if text:
        return str(text)
    output = getattr(resp, "output", None)
    if output:
        try:
            return _output_text(resp)
        except LLMError:
            pass
    if hasattr(resp, "__iter__") and not isinstance(resp, (str, bytes, dict)):
        chunks: list[str] = []
        final = None
        for ev in resp:
            piece = _event_delta(ev)
            if piece:
                chunks.append(piece)
            got = getattr(ev, "response", None)
            if got is not None:
                final = got
            typ = getattr(ev, "type", "") or ""
            if typ == "response.completed":
                final = getattr(ev, "response", None) or final
        if chunks:
            return "".join(chunks)
        if final is not None:
            return _output_text(final)
    return _output_text(resp)


def _consume_stream_manager(mgr) -> str:
    """SDK responses.stream() 的上下文管理器。"""
    if hasattr(mgr, "__enter__"):
        with mgr as stream:
            if hasattr(stream, "until_done"):
                stream.until_done()
            if hasattr(stream, "get_final_response"):
                return _output_text(stream.get_final_response())
            return _consume_any(stream)
    return _consume_any(mgr)


def _read_via_stream(client, payload: dict, timeout: float, level: str) -> str:
    """流式收包：推理过程有 SSE，代理不会因空闲掐线。"""
    stream_fn = getattr(getattr(client, "responses", None), "stream", None)
    if callable(stream_fn):
        return _consume_stream_manager(_call_variants(stream_fn, payload, timeout, level))
    resp = _call_variants(client.responses.create, payload, timeout, level, extra={"stream": True})
    return _consume_any(resp)


def _poll_response(client, response_id: str, timeout: float):
    retrieve = getattr(getattr(client, "responses", None), "retrieve", None)
    if not callable(retrieve):
        return None
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        time.sleep(2.0)
        last = retrieve(response_id, timeout=20.0)
        status = getattr(last, "status", None)
        if status in {"completed", "failed", "cancelled", "incomplete"}:
            break
    return last


def _read_via_background(client, payload: dict, timeout: float, level: str) -> str | None:
    """后台任务 + 轮询。长推理不占一条空闲 TCP，代理掐不着。"""
    try:
        resp = _call_variants(
            client.responses.create,
            payload,
            min(25.0, timeout),
            level,
            extra={"background": True, "store": True},
        )
    except TypeError:
        return None
    except Exception as exc:  # noqa: BLE001
        if _unsupported(exc, "background", "store") or is_transient(exc):
            log.info("llm background skip: %s", exc)
            return None
        raise
    status = getattr(resp, "status", None)
    if status not in {"queued", "in_progress"}:
        if getattr(resp, "output_text", None) or getattr(resp, "output", None):
            return _output_text(resp)
        return None
    rid = getattr(resp, "id", None)
    if not rid:
        return None
    log.info("llm background poll id=%s", rid)
    done = _poll_response(client, str(rid), timeout)
    if done is None:
        return None
    if getattr(done, "status", None) not in {None, "completed"}:
        raise LLMError(f"后台推理未完成: {getattr(done, 'status', None)}")
    return _output_text(done)


def _request_text(client, payload: dict, timeout: float, level: str, *, background: bool) -> str:
    """先流式；被掐过再试后台轮询；都不行才一次性等回包。"""
    if background:
        text = _read_via_background(client, payload, timeout, level)
        if text:
            log.info("llm via background")
            return text
    try:
        text = _read_via_stream(client, payload, timeout, level)
        log.info("llm via stream")
        return text
    except TypeError:
        pass
    except Exception as exc:  # noqa: BLE001
        if not _unsupported(exc, "stream", "streaming"):
            raise
    resp = _call_variants(client.responses.create, payload, timeout, level)
    log.info("llm via create")
    return _output_text(resp)


def complete(
    system: str,
    user: str,
    *,
    effort: str | None = None,
    timeout: float | None = None,
    fallback_input: str | None = None,
) -> tuple[str, int]:
    """调用 POST /v1/responses。优先流式，避免长推理空闲被代理掐断。"""
    t0 = time.time()
    last_exc: Exception | None = None
    level = normalize_effort(effort)
    timeout = float(timeout) if timeout else effort_timeout(level)
    current = user
    payload: dict = {
        "model": settings.llm_model,
        "instructions": system,
        "input": current,
        "reasoning": {"effort": level},
    }
    sleeps = (0.0,) + _RETRY_SLEEP
    got_slot = _LLM_SLOTS.acquire(timeout=max(timeout, 30.0))
    if not got_slot:
        raise LLMError("模型排队超时，上一轮还没结束")
    try:
        for i, pause in enumerate(sleeps):
            if pause:
                time.sleep(pause)
            if (
                i > 0
                and fallback_input
                and fallback_input != current
                and last_exc is not None
                and is_transient(last_exc)
            ):
                current = fallback_input
            payload["input"] = current
            http = None
            try:
                client, http = _open_client()
                text = _request_text(
                    client,
                    payload,
                    timeout,
                    level,
                    background=i > 0 and last_exc is not None and _idle_cut(last_exc),
                )
                return text, int((time.time() - t0) * 1000)
            except LLMError:
                raise
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                log.warning("llm attempt %s failed: %s: %s", i + 1, type(exc).__name__, exc)
                msg = str(exc).lower()
                if "reasoning" in msg and "reasoning" in payload:
                    payload.pop("reasoning", None)
                    continue
                if is_transient(exc) and i + 1 < len(sleeps):
                    continue
                break
            finally:
                if http is not None:
                    try:
                        http.close()
                    except Exception:
                        pass
    finally:
        _LLM_SLOTS.release()
    raise LLMError(format_llm_fail(last_exc or RuntimeError("未知错误"))) from last_exc


def complete_json(system: str, user: str) -> dict:
    """自由 JSON（新闻源巡检等），不是交易动作契约。"""
    text, _ms = complete(system, user)
    raw = (text or "").strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", raw, re.S)
        data = json.loads(m.group(0)) if m else None
    if not isinstance(data, dict):
        raise LLMError("巡检返回不是 JSON 对象")
    return data


def probe(
    prompt: str = "你好",
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
) -> dict:
    """发一句人话，必须拿到非空回复才算通。不走 JSON 格式，避免把「你好」卡死。"""
    key = (api_key if api_key not in (None, "") else settings.llm_api_key) or ""
    base = ((base_url if base_url not in (None, "") else settings.llm_base_url) or "").rstrip("/")
    name = (model if model not in (None, "") else settings.llm_model) or ""
    if not key:
        raise LLMError("未配置模型 API Key")
    if not base:
        raise LLMError("未配置模型 Base URL")
    if not name:
        raise LLMError("未配置模型名")
    text_in = (prompt or "").strip() or "你好"
    try:
        client = OpenAI(api_key=key, base_url=base, max_retries=0)
    except TypeError:
        client = OpenAI(api_key=key, base_url=base)
    level = normalize_effort(reasoning_effort)
    timeout = min(45.0, effort_timeout(level))
    t0 = time.time()
    last_exc: Exception | None = None
    text = ""
    for i, pause in enumerate((0.0, 2.0, 8.0)):
        if pause:
            time.sleep(pause)
        try:
            try:
                resp = client.responses.create(
                    model=name,
                    input=text_in,
                    reasoning={"effort": level},
                    extra_body={"reasoning_effort": level},
                    timeout=timeout,
                )
            except TypeError:
                try:
                    resp = client.responses.create(
                        model=name,
                        input=text_in,
                        reasoning={"effort": level},
                        timeout=timeout,
                    )
                except TypeError:
                    resp = client.responses.create(model=name, input=text_in, timeout=timeout)
            text = _output_text(resp).strip()
            last_exc = None
            break
        except LLMError:
            raise
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if is_transient(exc) and i < 2:
                continue
            raise LLMError(format_llm_fail(exc)) from exc
    if last_exc is not None:
        raise LLMError(format_llm_fail(last_exc)) from last_exc
    ms = int((time.time() - t0) * 1000)
    if not text:
        raise LLMError("模型返回空内容，不能用于后续调度")
    return {
        "ok": True,
        "prompt": text_in,
        "reply": text,
        "latency_ms": ms,
        "model": name,
        "base_url": base,
        "protocol": "responses",
        "reasoning_effort": level,
    }


def ping() -> str:
    """自检：必须能对话。返回回复正文。"""
    return str(probe("你好")["reply"])
