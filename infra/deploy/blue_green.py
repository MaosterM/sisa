"""Cross-platform blue-green deployment, switching, rollback, and verification CLI."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

# --- Constants & Repository Paths ---
VALID_COLORS: tuple[str, str] = ("blue", "green")
REPO_ROOT = Path(__file__).resolve().parents[2]
UPSTREAMS_DIR = REPO_ROOT / "infra" / "nginx" / "upstreams"
ACTIVE_UPSTREAM_FILE = UPSTREAMS_DIR / "active.conf"
LAST_COLOR_FILE = REPO_ROOT / ".sisa-last-bluegreen-color"
DEFAULT_ENV_FILE = REPO_ROOT / ".env.example"


# --- Environment & Docker Compose Helpers ---
def build_docker_env() -> dict[str, str]:
    """Build subprocess env with safe Windows DOCKER_CONFIG fallback if ACL-restricted."""
    env = os.environ.copy()
    if env.get("DOCKER_CONFIG"):
        return env  # Honor caller-provided DOCKER_CONFIG override

    if os.name == "nt":
        default_cfg = Path.home() / ".docker" / "config.json"
        if default_cfg.exists():
            try:
                default_cfg.read_text(encoding="utf-8")
            except PermissionError:
                # Avoid Docker Desktop Windows sandbox ACL errors on ~/.docker/config.json
                fallback_dir = Path(tempfile.gettempdir()) / "sisa-docker-cfg"
                fallback_dir.mkdir(parents=True, exist_ok=True)
                env["DOCKER_CONFIG"] = str(fallback_dir)
    return env


def resolve_router_url() -> str:
    """Resolve the local Nginx blue-green router base URL."""
    port = os.environ.get("API_ROUTER_PORT", "8080").strip() or "8080"
    return os.environ.get("SISA_ROUTER_URL", f"http://127.0.0.1:{port}").rstrip("/")


def compose_base_cmd(env_file: Path) -> list[str]:
    """Return base docker compose command including base + bluegreen overlay."""
    return [
        "docker",
        "compose",
        "-f",
        str(REPO_ROOT / "docker-compose.yml"),
        "-f",
        str(REPO_ROOT / "docker-compose.bluegreen.yml"),
        "--env-file",
        str(env_file),
    ]


def run_cmd(
    args: list[str],
    *,
    env: dict[str, str],
    capture: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run a subprocess command and raise a clear RuntimeError on failure."""
    proc = subprocess.run(
        args,
        cwd=str(REPO_ROOT),
        env=env,
        text=True,
        capture_output=capture,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"Command failed ({proc.returncode}): {' '.join(args)}\n{detail}")
    return proc


# --- Upstream State Helpers ---
def read_active_color() -> str | None:
    """Parse active color (blue or green) from infra/nginx/upstreams/active.conf."""
    if not ACTIVE_UPSTREAM_FILE.exists():
        return None
    text = ACTIVE_UPSTREAM_FILE.read_text(encoding="utf-8")
    match = re.search(r"server\s+api-(blue|green):8000", text)
    return match.group(1) if match else None


def write_active_upstream(color: str) -> None:
    """Atomically copy <color>.conf into active.conf inside the directory mount."""
    if color not in VALID_COLORS:
        raise ValueError(f"Invalid color {color!r}; expected one of {VALID_COLORS}")
    source_file = UPSTREAMS_DIR / f"{color}.conf"
    content = source_file.read_text(encoding="utf-8")
    tmp_file = UPSTREAMS_DIR / ".active.conf.tmp"
    tmp_file.write_text(content, encoding="utf-8")
    try:
        os.replace(tmp_file, ACTIVE_UPSTREAM_FILE)  # Atomic rename inside mounted directory
    except PermissionError:
        # Fallback for host file-lock edge cases on Windows bind mounts
        ACTIVE_UPSTREAM_FILE.write_text(content, encoding="utf-8")
        tmp_file.unlink(missing_ok=True)


def opposite_color(color: str) -> str:
    """Return the non-active release color."""
    return "green" if color == "blue" else "blue"


# --- Health & Metrics Verification Helpers ---
def wait_for_container_health(color: str, *, env_file: Path, env: dict[str, str]) -> None:
    """Verify api-<color> passes /healthz inside its container with matching color header."""
    service = f"api-{color}"
    probe_code = (
        "import json, sys, urllib.request; "
        "r = urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3); "
        "hdr = r.headers.get('X-Sisa-Release-Color', ''); "
        "body = json.load(r); "
        "assert r.status == 200 and body.get('status') == 'ok' and hdr == sys.argv[1], "
        "(r.status, hdr, body)"
    )
    deadline = time.monotonic() + 60.0
    last_err = ""
    while time.monotonic() < deadline:
        try:
            run_cmd(
                compose_base_cmd(env_file)
                + ["exec", "-T", service, "python", "-c", probe_code, color],
                env=env,
                capture=True,
            )
            return
        except RuntimeError as exc:
            last_err = str(exc)
            time.sleep(2.0)
    raise RuntimeError(f"Timed out waiting for {service} /healthz ({last_err})")


def verify_router_color(expected_color: str, *, router_url: str, samples: int = 3) -> None:
    """Poll /healthz and /metrics on api-router and assert zero 5xx and matching color."""
    health_url = f"{router_url}/healthz"
    metrics_url = f"{router_url}/metrics"
    build_info_re = re.compile(
        rf'sisa_build_info\{{[^}}]*color="{re.escape(expected_color)}"[^}}]*\}}\s+1(?:\.0)?'
    )

    # Allow Nginx worker reload a brief grace window before failing
    deadline = time.monotonic() + 15.0
    while True:
        try:
            for _ in range(samples):
                with urllib.request.urlopen(health_url, timeout=5) as resp:
                    if resp.status >= 500 or resp.status != 200:
                        raise RuntimeError(f"Unexpected /healthz status: {resp.status}")
                    got_color = resp.headers.get("X-Sisa-Release-Color", "")
                    payload = json.loads(resp.read().decode("utf-8"))
                    if payload.get("status") != "ok":
                        raise RuntimeError(f"Unhealthy payload: {payload}")
                    if got_color != expected_color:
                        raise RuntimeError(
                            f"Expected X-Sisa-Release-Color={expected_color}, got {got_color!r}"
                        )

            with urllib.request.urlopen(metrics_url, timeout=5) as m_resp:
                if m_resp.status != 200:
                    raise RuntimeError(f"Unexpected /metrics status: {m_resp.status}")
                metrics_text = m_resp.read().decode("utf-8")
                if not build_info_re.search(metrics_text):
                    raise RuntimeError(
                        f"/metrics missing sisa_build_info with color={expected_color!r}"
                    )
            return
        except (urllib.error.URLError, RuntimeError) as exc:
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"Router verification failed for color={expected_color}: {exc}"
                ) from exc
            time.sleep(0.5)


# --- Subcommand Implementations ---
def cmd_status(*, env_file: Path, env: dict[str, str]) -> int:
    """Print configured upstream color, rollback file, router health, and Compose state."""
    router_url = resolve_router_url()
    configured = read_active_color()
    last_color = (
        LAST_COLOR_FILE.read_text(encoding="utf-8").strip() if LAST_COLOR_FILE.exists() else None
    )
    router_health: dict[str, object] | str = "unreachable"
    try:
        with urllib.request.urlopen(f"{router_url}/healthz", timeout=3) as resp:
            router_health = {
                "http_status": resp.status,
                "release_color_header": resp.headers.get("X-Sisa-Release-Color"),
                "body": json.loads(resp.read().decode("utf-8")),
            }
    except Exception as exc:  # noqa: BLE001
        router_health = f"unreachable ({exc})"

    print(
        json.dumps(
            {
                "configured_upstream": configured,
                "last_previous_color": last_color,
                "router_url": router_url,
                "router_health": router_health,
            },
            indent=2,
        )
    )
    run_cmd(compose_base_cmd(env_file) + ["ps", "api-blue", "api-green", "api-router"], env=env)
    return 0


def cmd_switch(target: str, *, env_file: Path, env: dict[str, str]) -> int:
    """Switch api-router upstream to target color after health check and reload Nginx."""
    router_url = resolve_router_url()
    previous = read_active_color() or opposite_color(target)

    print(f"[blue-green] Checking health of api-{target}...")
    wait_for_container_health(target, env_file=env_file, env=env)

    print(f"[blue-green] Updating active.conf -> {target} and reloading api-router...")
    write_active_upstream(target)
    run_cmd(compose_base_cmd(env_file) + ["exec", "-T", "api-router", "nginx", "-t"], env=env)
    run_cmd(
        compose_base_cmd(env_file) + ["exec", "-T", "api-router", "nginx", "-s", "reload"],
        env=env,
    )

    verify_router_color(target, router_url=router_url)
    if previous in VALID_COLORS and previous != target:
        LAST_COLOR_FILE.write_text(f"{previous}\n", encoding="utf-8")
    print(f"[blue-green] Traffic switched to {target} (previous={previous}).")
    return 0


def cmd_deploy(target: str, *, env_file: Path, env: dict[str, str]) -> int:
    """Rebuild and start api-<target>, wait for health, and switch router traffic to it."""
    service = f"api-{target}"
    print(f"[blue-green] Building and starting {service}...")
    run_cmd(
        compose_base_cmd(env_file) + ["up", "-d", "--build", "--no-deps", service],
        env=env,
    )
    return cmd_switch(target, env_file=env_file, env=env)


def cmd_rollback(*, env_file: Path, env: dict[str, str]) -> int:
    """Revert active upstream to .sisa-last-bluegreen-color (or opposite active color)."""
    current = read_active_color() or "blue"
    target = opposite_color(current)
    if LAST_COLOR_FILE.exists():
        recorded = LAST_COLOR_FILE.read_text(encoding="utf-8").strip()
        if recorded in VALID_COLORS and recorded != current:
            target = recorded
    print(f"[blue-green] Rolling back from {current} -> {target}...")
    return cmd_switch(target, env_file=env_file, env=env)


def cmd_verify(*, env_file: Path, env: dict[str, str]) -> int:
    """Run full blue -> green -> rollback verification against live api-router."""
    router_url = resolve_router_url()
    print("[blue-green] Step 1/3: Ensure blue is active and verified...")
    cmd_switch("blue", env_file=env_file, env=env)
    verify_router_color("blue", router_url=router_url)

    print("[blue-green] Step 2/3: Switch traffic to green and verify zero-5xx cutover...")
    cmd_switch("green", env_file=env_file, env=env)
    verify_router_color("green", router_url=router_url)

    print("[blue-green] Step 3/3: Roll back to blue and verify restoration...")
    cmd_rollback(env_file=env_file, env=env)
    verify_router_color("blue", router_url=router_url)

    print("[blue-green] Verification passed: blue -> green -> blue rollback succeeded.")
    return 0


# --- CLI Entrypoint ---
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for blue-green deployment control."""
    parser = argparse.ArgumentParser(description="Sisa blue-green API deployment helper")
    parser.add_argument(
        "--env-file",
        type=Path,
        default=DEFAULT_ENV_FILE,
        help="Path to Compose env file (default: .env.example)",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="Show active color, rollback state, and container status")

    deploy_p = sub.add_parser("deploy", help="Build/start target color and switch traffic")
    deploy_p.add_argument("color", choices=VALID_COLORS)

    switch_p = sub.add_parser("switch", help="Switch active Nginx upstream to target color")
    switch_p.add_argument("color", choices=VALID_COLORS)

    sub.add_parser("rollback", help="Roll back traffic to previous color")
    sub.add_parser("verify", help="Verify blue -> green -> rollback end-to-end")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Dispatch requested blue-green deployment subcommand."""
    args = parse_args(argv)
    env = build_docker_env()
    env_file: Path = args.env_file.resolve()

    if args.command == "status":
        return cmd_status(env_file=env_file, env=env)
    if args.command == "deploy":
        return cmd_deploy(args.color, env_file=env_file, env=env)
    if args.command == "switch":
        return cmd_switch(args.color, env_file=env_file, env=env)
    if args.command == "rollback":
        return cmd_rollback(env_file=env_file, env=env)
    if args.command == "verify":
        return cmd_verify(env_file=env_file, env=env)
    raise ValueError(f"Unsupported command: {args.command}")


if __name__ == "__main__":
    sys.exit(main())
