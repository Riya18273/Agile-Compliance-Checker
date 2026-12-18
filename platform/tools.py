"""Tools: calls to outside systems, written as DATA and run by one fixed, reviewed runner.

A tool spec says: the method, the address template, which host it may talk to, which setting holds its credential, what the
arguments are and where they go (path, query or body), and a sample answer. No generated code is involved, so a person can
approve a read or a WRITE tool without a developer, and what runs is exactly what they read.

What the runner guarantees, whatever the spec says:
  - https only, to a host the spec names (or the host in a TOOL_ setting the person controls); never an IP address, localhost or a private address
  - no redirects are followed
  - a credential comes only from a setting named TOOL_<something>: a generated tool can never reuse the Jira, Anthropic or Teams secrets
  - any method but GET and HEAD is an outside change: the validator forces a human gate before it, and a live run makes the call only
    when the person ticked the box for outside changes; otherwise the call is shown, not sent (dry run)
  - demo runs never touch the network: they return the spec's sample answer
  - a cap on calls per run, a time limit, a cap on the size of the answer, and secrets scrubbed from everything it returns or logs
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Optional

READ_METHODS = ("GET", "HEAD")
METHODS = READ_METHODS + ("POST", "PUT", "PATCH", "DELETE")
TOOL_NAME = re.compile(r"^tool_[a-z][a-z0-9_]{2,40}$")
ENV_NAME = re.compile(r"^TOOL_[A-Z0-9_]{2,56}$")
HEADER_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9-]{1,40}$")
BAD_HEADERS = {"host", "content-length", "content-type", "transfer-encoding", "connection", "cookie"}
ARG_TYPES = {"str": str, "int": int, "float": (int, float), "bool": bool, "list": list, "dict": dict}
PLACEHOLDER = re.compile(r"\{([a-z][a-z0-9_]{0,40})\}")
MAX_BODY, MAX_ANSWER, MAX_SAMPLE = 20_000, 200_000, 20_000


class ToolError(Exception):
    """A tool call failed. The message is safe to show and to log: it never holds a secret."""


def is_write(spec: dict) -> bool:
    return str(spec.get("method", "GET")).upper() not in READ_METHODS


def _host_problem(host: str) -> Optional[str]:
    h = (host or "").lower().strip(".")
    if not h or "." not in h or h in ("localhost",) or h.endswith((".local", ".internal", ".localhost")):
        return f"host '{host}' is not allowed (it must be a public name)"
    try:
        ipaddress.ip_address(h.strip("[]"))
        return f"host '{host}' is an IP address, which is not allowed"
    except ValueError:
        return None


# ---------------------------------------------------------------- the spec

def tool_problems(spec: dict, existing: Optional[set] = None) -> list[str]:
    """Everything wrong with a proposed tool. An empty list means it is well formed (a person still reads it before it is active)."""
    out: list[str] = []
    name = spec.get("name", "")
    if not TOOL_NAME.match(name or ""):
        out.append(f"tool name '{name}' must look like tool_<what_it_does> (lowercase, digits, underscores)")
    elif existing and name in existing:
        out.append(f"'{name}' already exists")
    if not str(spec.get("description", "")).strip():
        out.append(f"{name}: a description is required")
    method = str(spec.get("method", "")).upper()
    if method not in METHODS:
        out.append(f"{name}: method must be one of {', '.join(METHODS)}")
    args = spec.get("args") or {}
    if not isinstance(args, dict) or any(not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", str(k)) or not isinstance(v, dict) or v.get("type") not in ARG_TYPES
                                         or v.get("in") not in ("path", "query", "body") for k, v in args.items()):
        out.append(f"{name}: args must map a name to {{type: str|int|float|bool|list|dict, in: path|query|body, required, description}}")
        args = {}
    if method in READ_METHODS and any(v.get("in") == "body" for v in args.values()):
        out.append(f"{name}: a {method} call cannot have a body")
    url = str(spec.get("url", ""))
    base_env = spec.get("base_env")
    if url.startswith("{base}"):
        if not base_env or not ENV_NAME.match(str(base_env)):
            out.append(f"{name}: a url starting with {{base}} needs base_env, a setting named TOOL_<something>")
        rest = url[len("{base}"):]
        if rest and not rest.startswith("/"):
            out.append(f"{name}: the url must continue with / after {{base}}")
    elif url.startswith("https://"):
        parsed = urllib.parse.urlsplit(url.replace("{", "x").replace("}", "x"))
        host = parsed.hostname or ""
        if "@" in parsed.netloc or ":" in parsed.netloc:
            out.append(f"{name}: the url cannot hold a user name, password or port")
        allowed = [str(h).lower() for h in (spec.get("allowed_hosts") or [])]
        if not allowed or host.lower() not in allowed:
            out.append(f"{name}: the url's host '{host}' must be listed in allowed_hosts")
        for h in allowed:
            p = _host_problem(h)
            if p:
                out.append(f"{name}: {p}")
        if "{" in url.split("//", 1)[1].split("/", 1)[0]:
            out.append(f"{name}: the host part of the url cannot contain an argument")
    else:
        out.append(f"{name}: the url must start with https:// or {{base}}")
    path_args = set(PLACEHOLDER.findall(url.replace("{base}", "")))
    for a in path_args:
        if a not in args or args[a].get("in") != "path":
            out.append(f"{name}: {{{a}}} in the url must be an argument with in: path")
    for a, v in args.items():
        if v.get("in") == "path" and a not in path_args:
            out.append(f"{name}: path argument '{a}' is not used in the url")
    auth = spec.get("auth") or {"type": "none"}
    at, envs = auth.get("type", "none"), auth.get("env") or []
    if at not in ("none", "bearer", "basic", "header"):
        out.append(f"{name}: auth.type must be none, bearer, basic or header")
    need = {"none": 0, "bearer": 1, "basic": 2, "header": 1}.get(at, 0)
    if len(envs) != need or any(not ENV_NAME.match(str(e)) for e in envs):
        out.append(f"{name}: auth.env must list {need} setting name(s), each named TOOL_<something>. A generated tool cannot use another secret")
    if at == "header" and (not HEADER_NAME.match(str(auth.get("header", ""))) or str(auth.get("header", "")).lower() in BAD_HEADERS):
        out.append(f"{name}: auth.header must be a plain header name such as X-Api-Key")
    body = spec.get("body")
    if body is not None:
        if method in READ_METHODS or not isinstance(body, dict):
            out.append(f"{name}: body must be an object and only on POST, PUT, PATCH or DELETE")
        else:
            for a in PLACEHOLDER.findall(json.dumps(body)):
                if a not in args or args[a].get("in") != "body":
                    out.append(f"{name}: {{{a}}} in the body must be an argument with in: body")
    max_calls, timeout = spec.get("max_calls", 10), spec.get("timeout", 15)
    if not (isinstance(max_calls, int) and 1 <= max_calls <= 50) or not (isinstance(timeout, (int, float)) and 1 <= timeout <= 30):
        out.append(f"{name}: max_calls must be 1 to 50 and timeout 1 to 30 seconds")
    if "sample" not in spec or len(json.dumps(spec.get("sample"), default=str)) > MAX_SAMPLE:
        out.append(f"{name}: a sample answer is required (it is what demo runs return) and must be small")
    ex = spec.get("example_args")
    if not isinstance(ex, dict):
        out.append(f"{name}: example_args is required: it is what the review screen shows being sent")
    elif not any("args must map" in p for p in out):
        try:
            _check_args(spec, ex)
        except ToolError as e:
            out.append(f"{name}: example_args: {e}")
    for path in (spec.get("response") or {}).get("pick", {}).values():
        if not re.fullmatch(r"[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)*", str(path)):
            out.append(f"{name}: response.pick paths look like data.items.0.id")
    return out


def _check_args(spec: dict, args: dict) -> dict:
    declared = spec.get("args") or {}
    for k in args:
        if k not in declared:
            raise ToolError(f"unknown argument '{k}'")
    clean = {}
    for k, meta in declared.items():
        if args.get(k) is None:
            if meta.get("required", True):
                raise ToolError(f"argument '{k}' is required")
            continue
        v, t = args[k], ARG_TYPES[meta["type"]]
        if isinstance(v, bool) and meta["type"] in ("int", "float"):
            raise ToolError(f"argument '{k}' must be {meta['type']}")
        if not isinstance(v, t):
            raise ToolError(f"argument '{k}' must be {meta['type']}")
        if isinstance(v, str) and len(v) > 5000:
            raise ToolError(f"argument '{k}' is too long")
        clean[k] = v
    return clean


def _fill(node, args):
    """Fill {arg} in a body template. A value that is exactly one placeholder keeps its type; inside text it becomes text."""
    if isinstance(node, str):
        m = PLACEHOLDER.fullmatch(node)
        if m:
            return args.get(m.group(1))
        return PLACEHOLDER.sub(lambda m: str(args.get(m.group(1), "")), node)
    if isinstance(node, list):
        return [_fill(x, args) for x in node]
    if isinstance(node, dict):
        return {k: _fill(v, args) for k, v in node.items()}
    return node


def _prune(node):
    """An optional argument that was not given leaves no null in the body."""
    if isinstance(node, dict):
        return {k: _prune(v) for k, v in node.items() if v is not None}
    if isinstance(node, list):
        return [_prune(x) for x in node]
    return node


def render(spec: dict, args: dict, env: dict) -> dict:
    """The exact request: {method, url, headers (names only shown), body}. Raises ToolError if it would break a rule."""
    args = _check_args(spec, args)
    declared = spec.get("args") or {}
    url = str(spec["url"])
    if url.startswith("{base}"):
        base = str(env.get(spec.get("base_env", ""), "")).rstrip("/")
        if not base:
            raise ToolError(f"the setting {spec.get('base_env')} is not set")
        if not base.startswith("https://"):
            raise ToolError(f"the setting {spec.get('base_env')} must be an https:// address")
        p = urllib.parse.urlsplit(base)
        if "@" in p.netloc or ":" in p.netloc or _host_problem(p.hostname or ""):
            raise ToolError(f"the setting {spec.get('base_env')} is not an allowed address ({_host_problem(p.hostname or '') or 'no user name, password or port'})")
        url = base + url[len("{base}"):]
    url = PLACEHOLDER.sub(lambda m: urllib.parse.quote(str(args[m.group(1)]), safe="") if m.group(1) in args else m.group(0), url)
    if PLACEHOLDER.search(url.split("//", 1)[1]):
        raise ToolError("a path argument is missing")
    query = {k: ("true" if v is True else "false" if v is False else v) for k, v in args.items() if declared[k]["in"] == "query"}
    if query:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(query, doseq=True)
    body = None
    if str(spec["method"]).upper() not in READ_METHODS:
        body = _prune(_fill(spec["body"], args)) if spec.get("body") is not None else {k: v for k, v in args.items() if declared[k]["in"] == "body"}
        if len(json.dumps(body, default=str)) > MAX_BODY:
            raise ToolError("the request body is too large")
    host = urllib.parse.urlsplit(url).hostname or ""
    if spec.get("allowed_hosts") and host.lower() not in [h.lower() for h in spec["allowed_hosts"]]:
        raise ToolError(f"host '{host}' is not allowed for this tool")
    return {"method": str(spec["method"]).upper(), "url": url, "host": host, "body": body, "auth": (spec.get("auth") or {}).get("type", "none")}


def pick(data, paths: dict):
    out = {}
    for name, path in paths.items():
        cur = data
        for part in str(path).split("."):
            if isinstance(cur, list) and part.isdigit():
                cur = cur[int(part)] if int(part) < len(cur) else None
            elif isinstance(cur, dict):
                cur = cur.get(part)
            else:
                cur = None
            if cur is None:
                break
        out[name] = cur
    return out


def review_request(spec: dict) -> dict:
    """What the review screen shows: the request rendered from the example arguments, with the credential shown as its setting name."""
    fake = {spec.get("base_env", ""): "https://api.example.com"} if spec.get("base_env") else {}
    r = render(spec, spec["example_args"], fake)
    a = spec.get("auth") or {"type": "none"}
    shown = {"none": "no credential", "bearer": f"Authorization: Bearer <{(a.get('env') or ['?'])[0]}>", "basic": "Authorization: Basic <" + " : ".join(a.get("env") or []) + ">",
             "header": f"{a.get('header')}: <{(a.get('env') or ['?'])[0]}>"}[a.get("type", "none")]
    return {"method": r["method"], "url": r["url"], "credential": shown, "body": r["body"], "writes_outside": is_write(spec), "host": r["host"]}


# ---------------------------------------------------------------- the runner

def _default_transport(req: dict, headers: dict, timeout: float):
    """One https request, no redirects, answer capped. Refuses a host that resolves to a private or local address."""
    host = urllib.parse.urlsplit(req["url"]).hostname or ""
    try:
        for fam, _, _, _, sa in socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP):
            ip = ipaddress.ip_address(sa[0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                raise ToolError(f"host '{host}' resolves to a private address, which is not allowed")
    except socket.gaierror:
        raise ToolError(f"host '{host}' could not be found")

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    data = json.dumps(req["body"]).encode() if req["body"] is not None else None
    r = urllib.request.Request(req["url"], data=data, method=req["method"], headers={"Accept": "application/json", **({"Content-Type": "application/json"} if data is not None else {}), **headers})
    try:
        with urllib.request.build_opener(NoRedirect).open(r, timeout=timeout) as resp:
            return resp.status, resp.read(MAX_ANSWER + 1)
    except urllib.error.HTTPError as e:
        return e.code, e.read(2000)
    except (urllib.error.URLError, socket.timeout, TimeoutError) as e:
        raise ToolError(f"the call did not complete: {type(e).__name__}")


class ToolRunner:
    """Runs tools for one run. mode 'demo' never uses the network. allow_writes must be True for a live outside change to be sent."""

    def __init__(self, tools: dict, mode: str = "demo", allow_writes: bool = False, env: Optional[dict] = None, transport: Optional[Callable] = None,
                 audit: Optional[Callable] = None, run_label: str = ""):
        self.tools, self.mode, self.allow_writes = tools, mode, allow_writes
        self.env = os.environ if env is None else env
        self.transport, self.audit, self.run_label = transport or _default_transport, audit or (lambda *a, **k: None), run_label
        self.counts: dict[str, int] = {}

    def _secrets(self, spec):
        envs = list((spec.get("auth") or {}).get("env") or []) + ([spec["base_env"]] if spec.get("base_env") else [])
        return [str(self.env.get(e)) for e in envs if self.env.get(e) and len(str(self.env.get(e))) >= 6]

    @staticmethod
    def _scrub(text, secrets):
        for s in secrets:
            text = text.replace(s, "***")
        return text

    def call(self, name: str, args: dict) -> dict:
        spec = self.tools.get(name)
        if spec is None:
            raise ToolError(f"unknown tool '{name}'")
        self.counts[name] = self.counts.get(name, 0) + 1
        if self.counts[name] > int(spec.get("max_calls", 10)):
            raise ToolError(f"{name} was called more than {spec.get('max_calls', 10)} times in one run, which is its limit")
        write = is_write(spec)
        if self.mode == "demo":
            env = {spec.get("base_env", ""): "https://api.example.com"} if spec.get("base_env") else {}
            req = render(spec, args, env)
            out = {"ok": True, "dry_run": True, "write": write, "reason": "demo data: nothing was sent", "request": {k: req[k] for k in ("method", "url", "body")}, "data": spec.get("sample")}
            self.audit("tool_call", tool=name, method=req["method"], host=req["host"], dry_run=True, reason="demo", run=self.run_label)
            return out
        req = render(spec, args, self.env)
        secrets = self._secrets(spec)
        if write and not self.allow_writes:
            self.audit("tool_call", tool=name, method=req["method"], host=req["host"], dry_run=True, reason="outside changes not allowed", run=self.run_label)
            return {"ok": True, "dry_run": True, "write": write, "reason": "outside changes were not allowed for this run, so nothing was sent",
                    "request": {k: req[k] for k in ("method", "url", "body")}, "data": spec.get("sample")}
        headers = {}
        auth = spec.get("auth") or {"type": "none"}
        vals = [self.env.get(e) for e in auth.get("env") or []]
        if any(not v for v in vals):
            missing = [e for e, v in zip(auth.get("env") or [], vals) if not v]
            raise ToolError(f"the setting {', '.join(missing)} is not set. Add it to the project's .env file")
        if auth["type"] == "bearer":
            headers["Authorization"] = f"Bearer {vals[0]}"
        elif auth["type"] == "basic":
            import base64
            headers["Authorization"] = "Basic " + base64.b64encode(f"{vals[0]}:{vals[1]}".encode()).decode()
        elif auth["type"] == "header":
            headers[auth["header"]] = vals[0]
        status, raw = self.transport(req, headers, float(spec.get("timeout", 15)))
        text = self._scrub(raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw), secrets)
        self.audit("tool_call", tool=name, method=req["method"], host=req["host"], dry_run=False, status=status, body_sha=hashlib.sha256(json.dumps(req["body"], default=str).encode()).hexdigest()[:12], run=self.run_label)
        if len(text) > MAX_ANSWER:
            raise ToolError("the answer was larger than the limit")
        if not 200 <= status < 300:
            raise ToolError(f"{name} answered HTTP {status}: {text[:300]}")
        try:
            data = json.loads(text) if text.strip() else None
        except ValueError:
            data = text
        picks = (spec.get("response") or {}).get("pick")
        return {"ok": True, "dry_run": False, "write": write, "status": status, "request": {"method": req["method"], "url": req["url"]}, "data": pick(data, picks) if picks and isinstance(data, (dict, list)) else data}
