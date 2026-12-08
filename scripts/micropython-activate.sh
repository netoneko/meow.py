# This file must be used with ". scripts/micropython-activate.sh" (or
# "source scripts/micropython-activate.sh") from a shell. Plain POSIX
# sh/ash/dash work, as do bash and zsh. You cannot run it directly.
#
# Analog of ./venv/bin/activate for the MicroPython environment at
# ./venv-micropython: puts ./venv-micropython/bin first on PATH (so `micropython`
# resolves to the venv wrapper) and points MICROPYPATH (MicroPython's module
# search path, the site-packages analog) at ./venv-micropython/lib.

# Best-effort direct-execution guard. When the script is run ("$ sh ..." or
# "./scripts/...") $0 is this file; when it is dot-sourced, $0 stays the
# caller's shell or script. This must not rely on BASH_SOURCE: plain sh
# dies on bash-isms.
case "$0" in
    *micropython-activate.sh)
        echo "You must source this script: \$ . $0" >&2
        exit 33
        ;;
esac

# forget a deactivate from a previously activated environment
unset -f deactivate >/dev/null 2>&1 || true

deactivate () {
    # reset old environment variables
    if [ -n "${_OLD_VIRTUAL_PATH+x}" ]; then
        PATH="$_OLD_VIRTUAL_PATH"
        export PATH
        unset _OLD_VIRTUAL_PATH
    fi
    if [ -n "${_OLD_MICROPYPATH+x}" ]; then
        MICROPYPATH="$_OLD_MICROPYPATH"
        export MICROPYPATH
        unset _OLD_MICROPYPATH
    fi
    if [ -n "${_OLD_PS1+x}" ]; then
        PS1="$_OLD_PS1"
        export PS1
        unset _OLD_PS1
    fi
    unset VIRTUAL_ENV
    unset -f deactivate
}

# save the current environment so deactivate() can restore it
_OLD_VIRTUAL_PATH="$PATH"
_OLD_MICROPYPATH="${MICROPYPATH-}"
_OLD_PS1="${PS1-}"
export _OLD_VIRTUAL_PATH _OLD_MICROPYPATH _OLD_PS1

# resolve the venv root. BASH_SOURCE is this file when bash sourced it;
# POSIX sh has no such thing, so fall back to $0 (zsh sets $0 to the
# sourced file, so that is correct there; ash/dash leave $0 as the shell
# name when dot-sourcing and the repo-root-relative fallback applies --
# or set MEOW_VENV_ROOT to source from anywhere under plain sh).
if [ -n "${MEOW_VENV_ROOT-}" ]; then
    VIRTUAL_ENV="$MEOW_VENV_ROOT"
else
    if [ -n "${BASH_SOURCE-}" ]; then
        _MEOW_SELF="$BASH_SOURCE"
    else
        _MEOW_SELF="$0"
    fi
    case "$_MEOW_SELF" in
        # sourced through the venv-micropython/bin/activate symlink
        */venv-micropython/bin/*) VIRTUAL_ENV="${_MEOW_SELF%/bin/*}" ;;
        # sourced by repo-relative path; the first strip handles
        # absolute/leading-slash forms, the fallback the bare relative
        # form "scripts/micropython-activate.sh" (sh scripts/... is
        # caught by the direct-execution guard above)
        */scripts/micropython-activate.sh|scripts/micropython-activate.sh)
            _MEOW_ROOT="${_MEOW_SELF%/scripts/micropython-activate.sh}"
            if [ "$_MEOW_ROOT" = "$_MEOW_SELF" ]; then
                _MEOW_ROOT="${_MEOW_SELF%scripts/micropython-activate.sh}"
            fi
            VIRTUAL_ENV="${_MEOW_ROOT:-.}/venv-micropython"
            ;;
        *) VIRTUAL_ENV="venv-micropython" ;;
    esac
    unset _MEOW_SELF _MEOW_ROOT
fi
VIRTUAL_ENV="$(cd "$VIRTUAL_ENV" 2>/dev/null && pwd)"
export VIRTUAL_ENV

if [ ! -f "$VIRTUAL_ENV/bin/micropython" ]; then
    echo "micropython-activate: no interpreter found at $VIRTUAL_ENV/bin/micropython" >&2
    echo "source this file as '. scripts/micropython-activate.sh' from the repo root," >&2
    echo "or '. venv-micropython/bin/activate' from anywhere." >&2
    return 1 2>/dev/null || exit 1
fi

# venv interpreter first on PATH
PATH="$VIRTUAL_ENV/bin:$PATH"
export PATH

# venv lib first on MicroPython's module search path (keep frozen + defaults)
if [ -n "${MICROPYPATH-}" ]; then
    MICROPYPATH="$VIRTUAL_ENV/lib:$MICROPYPATH"
else
    MICROPYPATH="$VIRTUAL_ENV/lib:.frozen:/root/.micropython/lib:/usr/lib/micropython"
fi
export MICROPYPATH

PS1="(micropython) ${PS1-}"
export PS1

hash -r 2>/dev/null || true
