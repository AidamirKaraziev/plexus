"""Read the Codex model catalog and resolve the Plexus model profile."""

import argparse
import json
import queue
import os
import re
import subprocess
import threading
import time

ROLES = ("root", "astra", "sol", "terra")
ASTRA = "gpt-6.3-astra"
SOL = "gpt-6.2-sol"
TERRA = "gpt-6.1-terra"
PROFILES = {
    "balanced": ((ASTRA, "low"), (ASTRA, "low"), (SOL, "medium"), (TERRA, "low")),
    "economy": ((SOL, "low"), (ASTRA, "low"), (SOL, "low"), (TERRA, "low")),
    "quality": ((ASTRA, "high"), (ASTRA, "high"), (SOL, "high"), (TERRA, "medium")),
}
CATALOG_TIMEOUT = 15
ROUTE_EFFORTS = ("low", "medium", "high")


def validate_routes(routes, defaults, roles, catalog=None):
    """Validate project task routes; inherited efforts follow resolved roles."""
    if not isinstance(routes, dict) or routes.keys() != defaults.keys():
        raise ValueError("routes должен содержать все задачи из распределения Plexus")
    result = {}
    for task in defaults:
        route = routes[task]
        if not isinstance(route, dict) or route.keys() != {"role", "effort"}:
            raise ValueError(f"{task}: маршрут должен содержать role и effort")
        role, effort = route["role"], route["effort"]
        if role not in ROLES or (effort is not None and effort not in ROUTE_EFFORTS):
            raise ValueError(f"{task}: неверная роль или уровень размышления")
        model = roles[role]["model"]
        if catalog is not None and effort is not None and effort not in catalog[model]:
            raise ValueError(f"{task}: модель {model} не поддерживает уровень {effort}")
        result[task] = {"role": role, "effort": effort}
    return result


def _read_responses(stdout, responses):
    try:
        for line in stdout:
            responses.put(line)
    finally:
        responses.put(None)


def discover(cli=None) -> dict[str, list[str]]:
    """Return selectable model IDs and reasoning efforts from Codex App Server."""
    cli = cli or os.environ.get("CODEX_APP_RUNTIME_CLI_PATH") or "codex"
    try:
        process = subprocess.Popen(
            [cli, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
        )
    except OSError as error:
        raise ValueError(f"Cannot start Codex CLI {cli}: {error}") from error

    responses = queue.Queue()
    reader = threading.Thread(target=_read_responses, args=(process.stdout, responses), daemon=True)
    reader.start()
    deadline = time.monotonic() + CATALOG_TIMEOUT

    def send(message):
        try:
            process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()
        except OSError as error:
            raise ValueError("Codex App Server closed its input") from error

    def request(request_id, method, params):
        send({"id": request_id, "method": method, "params": params})
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError(f"Codex App Server timed out during {method}")
            try:
                line = responses.get(timeout=remaining)
            except queue.Empty as error:
                raise ValueError(f"Codex App Server timed out during {method}") from error
            if line is None:
                raise ValueError(f"Codex App Server exited during {method}")
            try:
                message = json.loads(line)
            except ValueError as error:
                raise ValueError(f"Invalid JSON from Codex App Server during {method}") from error
            if not isinstance(message, dict) or message.get("id") != request_id:
                continue
            if "error" in message:
                raise ValueError(f"Codex App Server {method} failed: {message['error']}")
            result = message.get("result")
            if not isinstance(result, dict):
                raise ValueError(f"Invalid Codex App Server response to {method}")
            return result

    try:
        request(0, "initialize", {"clientInfo": {"name": "plexus", "version": "3.0.0"}})
        send({"method": "initialized"})
        catalog = {}
        params = {"limit": 100, "includeHidden": False}
        cursors = set()
        request_id = 1
        while True:
            page = request(request_id, "model/list", params)
            try:
                for model in page["data"]:
                    if not model.get("hidden", False):
                        catalog[model["id"]] = [
                            item["reasoningEffort"] for item in model["supportedReasoningEfforts"]
                        ]
            except (KeyError, TypeError, AttributeError) as error:
                raise ValueError("Invalid model data in Codex App Server catalog") from error
            cursor = page.get("nextCursor")
            if cursor is None:
                return catalog
            if not isinstance(cursor, str) or cursor in cursors:
                raise ValueError("Invalid pagination cursor in Codex App Server catalog")
            cursors.add(cursor)
            params["cursor"] = cursor
            request_id += 1
    finally:
        process.terminate()
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        reader.join(timeout=1)
        process.stdin.close()
        process.stdout.close()


def _alternative(available, model, effort, default_model):
    family = model.rsplit("-", 1)[-1]
    def version(name):
        return tuple(map(int, re.findall(r"\d+",name)))
    same_family = [
        candidate for candidate in sorted(available, key=version, reverse=True)
        if candidate.endswith(f"-{family}")
    ]
    candidates = (model, default_model, *same_family, ASTRA, SOL, TERRA, *sorted(available))
    for candidate in candidates:
        efforts = available.get(candidate)
        if efforts:
            return candidate, next(
                preference for preference in (effort, "low", efforts[0]) if preference in efforts
            )
    return None


def resolve(catalog, profile="balanced", overrides=None, policy=None, accept_fallback=False):
    """Validate all four roles against the accessible catalog and local policy."""
    if profile not in (*PROFILES, "custom"):
        raise ValueError(f"Unknown model profile: {profile}")
    if overrides is None:
        overrides = {}
    if policy is None:
        policy = {}
    if not isinstance(overrides, dict) or not isinstance(policy, dict):
        raise ValueError("Model overrides and policy must be objects")
    if set(overrides) - set(ROLES):
        raise ValueError(f"Unknown model roles: {', '.join(sorted(set(overrides) - set(ROLES)))}")

    allowed = policy.get("allowed", list(catalog))
    if not isinstance(allowed, list) or not all(isinstance(item, str) for item in allowed):
        raise ValueError("Model policy allowed must be a list of model IDs")
    max_threads = policy.get("max_threads", len(ROLES) - 1)
    if type(max_threads) is not int or max_threads < 1:
        raise ValueError("Model policy max_threads must be a positive integer")

    available = {model: catalog[model] for model in allowed if model in catalog}
    defaults = PROFILES.get(profile, ((None, None),) * len(ROLES))
    result = {}
    errors = []
    for role, (default_model, default_effort) in zip(ROLES, defaults):
        override = overrides.get(role, {})
        if not isinstance(override, dict) or set(override) - {"model", "effort"}:
            raise ValueError(f"{role}: expected an override with model and/or effort")
        model = override.get("model", default_model)
        effort = override.get("effort", default_effort)
        if not isinstance(model, str) or not model or not isinstance(effort, str) or not effort:
            raise ValueError(f"{role}: a model ID and reasoning effort are required")

        if model not in catalog:
            reason = "model is unavailable in the Codex catalog"
        elif model not in available:
            reason = "model is excluded by policy"
        elif effort not in available[model]:
            reason = "reasoning effort is unsupported"
        else:
            result[role] = {"model": model, "effort": effort}
            continue

        alternative = _alternative(available, model, effort, default_model)
        if alternative and accept_fallback:
            result[role] = dict(zip(("model", "effort"), alternative))
            continue
        suggestion = f"; possible replacement: {alternative[0]}/{alternative[1]}" if alternative else ""
        errors.append(f"{role}: {model}/{effort}: {reason}{suggestion}")

    if errors:
        raise ValueError("\n".join(errors))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Read the accessible Codex model catalog")
    parser.add_argument("--cli", default=os.environ.get("CODEX_APP_RUNTIME_CLI_PATH") or "codex")
    args = parser.parse_args()
    try:
        print(json.dumps(discover(args.cli), ensure_ascii=False, indent=2))
    except ValueError as error:
        parser.exit(1, f"{error}\n")
