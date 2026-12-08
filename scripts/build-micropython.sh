#!/usr/bin/env bash
#
# scripts/build-micropython.sh
#
# Clones (or updates) the MicroPython source, builds the unix port for the
# host architecture with TLS enabled (the default "standard" unix variant
# includes the ssl module backed by mbedTLS), and installs the resulting
# interpreter into ./venv-micropython/bin/micropython.bin. The venv wrapper
# (venv-micropython/bin/micropython) automatically prefers that binary over
# the system one, so afterwards:
#
#     source scripts/micropython-activate.sh
#     micropython meow_test.py      # runs with ssl/TLS available
#
# Usage:
#   scripts/build-micropython.sh            # build + install + import check
#   scripts/build-micropython.sh --smoke    # additionally do a live HTTPS GET
#
# Environment overrides:
#   MP_VERSION   git tag/branch to build (default: v1.29.0, matching the
#                prebuilt interpreter originally used by this venv; use
#                MP_VERSION=master to track the tip)
#   MP_SRC_DIR   source tree location (default: <repo>/.micropython-src/micropython)
#   VENV         venv root (default: <repo>/venv-micropython)
#   JOBS         parallel make jobs (default: 2; higher values can wedge in
#                restricted sandboxes that limit process creation)
#   SKIP_DEPS=1  do not attempt to install build dependencies

set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="${VENV:-$ROOT/venv-micropython}"
SRC_DIR="${MP_SRC_DIR:-$ROOT/.micropython-src/micropython}"
MP_VERSION="${MP_VERSION:-v1.29.0}"
JOBS="${JOBS:-2}"
BUILD_LOG="$ROOT/.micropython-src/build.log"

SMOKE=0
for arg in "$@"; do
    case "$arg" in
        --smoke) SMOKE=1 ;;
        -h|--help) sed -n '2,30p' "$0"; exit 0 ;;
        *) echo "unknown argument: $arg (usage: $0 [--smoke])" >&2; exit 2 ;;
    esac
done

log() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }

# GNU Make >= 4.4 defaults to a FIFO-based jobserver, but some sandboxed
# environments block mkfifo, which wedges recipe execution. Force the classic
# pipe-based jobserver there. Only set on 4.4+: older makes error out on
# unknown options.
if make --version 2>/dev/null | head -n 1 | grep -qE 'GNU Make (4\.[4-9]|[5-9]\.)'; then
    export MAKEFLAGS="${MAKEFLAGS:+$MAKEFLAGS }--jobserver-style=pipe"
    log "make >= 4.4: forcing pipe jobserver (sandbox may block mkfifo)"
fi

# --- dependencies -----------------------------------------------------------

ensure_deps() {
    local missing="" cmd
    for cmd in git make gcc pkg-config; do
        command -v "$cmd" >/dev/null 2>&1 || missing="$missing $cmd"
    done

    # libffi headers are required by the unix port (MICROPY_PY_FFI)
    local need_libffi=0
    pkg-config --exists libffi 2>/dev/null || need_libffi=1

    if [ -n "$missing" ] || [ "$need_libffi" = 1 ]; then
        if [ "${SKIP_DEPS:-0}" = 1 ]; then
            die "missing build deps:$missing${need_libffi:+ libffi-dev} (SKIP_DEPS=1 set)"
        fi
        if command -v apt-get >/dev/null 2>&1 && [ "$(id -u)" = 0 ]; then
            log "installing build dependencies via apt-get"
            apt-get update -qq
            DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
                build-essential pkg-config libffi-dev git ca-certificates
        elif command -v apk >/dev/null 2>&1 && [ "$(id -u)" = 0 ]; then
            log "installing build dependencies via apk"
            apk add --no-cache build-base pkgconfig libffi-dev git ca-certificates
        else
            die "missing build deps:$missing${need_libffi:+ libffi-dev}
install them manually, e.g.:
    debian/ubuntu:  apt install build-essential pkg-config libffi-dev
    alpine:         apk add build-base pkgconfig libffi-dev
    fedora:         dnf install gcc make pkgconf libffi-devel
or run me as root on debian, or set SKIP_DEPS=1 to proceed anyway"
        fi
    fi

    command -v git >/dev/null 2>&1 || die "git is required"
    command -v make >/dev/null 2>&1 || die "make is required"
    command -v gcc  >/dev/null 2>&1 || die "gcc is required"
    pkg-config --exists libffi 2>/dev/null || die "libffi development headers still missing"
}

ensure_deps

# --- fetch source -----------------------------------------------------------

if [ -d "$SRC_DIR/.git" ]; then
    log "updating existing source tree at $SRC_DIR -> $MP_VERSION"
    git -C "$SRC_DIR" fetch --depth 1 --force origin \
        "refs/tags/$MP_VERSION:refs/tags/$MP_VERSION" >/dev/null 2>&1 \
        || git -C "$SRC_DIR" fetch --depth 1 --force origin \
            "$MP_VERSION" >/dev/null 2>&1 \
        || true
    git -C "$SRC_DIR" checkout --force "$MP_VERSION" \
        || die "cannot check out '$MP_VERSION'; try: MP_VERSION=master $0"
else
    log "cloning micropython '$MP_VERSION' (shallow)"
    mkdir -p "$(dirname -- "$SRC_DIR")"
    if ! git clone --depth 1 --branch "$MP_VERSION" \
        https://github.com/micropython/micropython.git "$SRC_DIR"; then
        die "could not clone '$MP_VERSION' (bad tag/branch or no network);
try: MP_VERSION=master $0"
    fi
fi

# --- sandbox patch ----------------------------------------------------------
# Some sandboxed environments (this one included) block SysV IPC (semget), which
# multiprocessing's thread pools need even though they never spawn processes.
# Patch makeqstrdefs.py with a serial fallback. Idempotent: git checkout --force
# above restores the pristine file on every run, so we re-apply as needed.
QSTR_SCRIPT="$SRC_DIR/py/makeqstrdefs.py"
if [ -f "$QSTR_SCRIPT" ] && ! grep -q "_SerialPool" "$QSTR_SCRIPT"; then
    log "applying serial-pool fallback to makeqstrdefs.py (sandbox-safe build)"
    python3 - "$QSTR_SCRIPT" <<'PYEOF'
import sys

path = sys.argv[1]
src = open(path).read()
old = "    p = multiprocessing.dummy.Pool(cpus)\n"
new = """    try:
        p = multiprocessing.dummy.Pool(cpus)
    except Exception:
        # Sandboxes that block SysV IPC break even thread-based pools (their
        # queues need SemLock). Serial fallback preserves imap chunk order.
        class _SerialPool:
            def imap(self, fn, chunks):
                for chunk in chunks:
                    yield fn(chunk)

        p = _SerialPool()
"""
assert src.count(old) == 1, "unexpected makeqstrdefs.py layout"
open(path, "w").write(src.replace(old, new))
PYEOF
fi

# --- build ------------------------------------------------------------------

run_make() {
    mkdir -p "$(dirname -- "$BUILD_LOG")"
    if ! make "$@" >>"$BUILD_LOG" 2>&1; then
        echo "--- last 40 lines of $BUILD_LOG ---" >&2
        tail -n 40 "$BUILD_LOG" >&2
        die "build failed (full log: $BUILD_LOG)"
    fi
}

log "building mpy-cross ($JOBS jobs, $(uname -m))"
run_make -C "$SRC_DIR/mpy-cross" -j"$JOBS"

log "fetching port submodules (mbedTLS et al)"
run_make -C "$SRC_DIR/ports/unix" submodules

log "building unix port (standard variant: includes ssl/mbedTLS)"
run_make -C "$SRC_DIR/ports/unix" VARIANT=standard -j"$JOBS"

BIN_SRC="$SRC_DIR/ports/unix/build-standard/micropython"
[ -x "$BIN_SRC" ] || die "expected binary not found at $BIN_SRC"

# --- install into venv ------------------------------------------------------

mkdir -p "$VENV/bin"
install -m 0755 "$BIN_SRC" "$VENV/bin/micropython.bin"
log "installed: $VENV/bin/micropython.bin"

log "verifying ssl module via venv wrapper"
"$VENV/bin/micropython" -c 'import ssl, sys
print("interpreter:", sys.version.split(";")[1].strip())
print("ssl module ok:", ssl)' || die "fresh binary cannot import ssl"

# --- optional live TLS smoke test -------------------------------------------

if [ "$SMOKE" = 1 ]; then
    log "TLS smoke test: HTTPS GET https://example.com"
    smoke_py="$(mktemp /tmp/mp-smoke-XXXXXX.py)"
    trap 'rm -f "$smoke_py"' EXIT
    cat >"$smoke_py" <<'PY'
import sys, ssl, socket

CA_PATHS = (
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/cert.pem",
)

ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
have_ca = False
for ca in CA_PATHS:
    try:
        ctx.load_verify_locations(cafile=ca)
        have_ca = True
        break
    except OSError:
        pass
if not have_ca:
    print("note: no system CA bundle found; skipping cert verification")
    ctx.verify_mode = ssl.CERT_NONE

try:
    family, typ, proto, _, addr = socket.getaddrinfo("example.com", 443)[0]
    sock = socket.socket(family, typ, proto)
    sock.settimeout(10)
    sock.connect(addr)
    tls = ctx.wrap_socket(sock, server_hostname="example.com")
    tls.send(b"GET / HTTP/1.0\r\nHost: example.com\r\n\r\n")
    resp = tls.read(256)
except OSError as e:
    print("FAIL: TLS request failed:", e)
    sys.exit(1)

line = resp.split(b"\r\n")[0] if resp else b"<empty>"
print("smoke OK:", line.decode())
PY
    "$VENV/bin/micropython" "$smoke_py"
fi

log "done - source scripts/micropython-activate.sh, then run your tests"
