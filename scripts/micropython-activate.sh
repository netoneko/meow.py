# This file must be used with "source scripts/micropython-activate.sh" *from bash*
# you cannot run it directly.
#
# Analog of ./venv/bin/activate for the MicroPython environment at
# ./venv-micropython: puts ./venv-micropython/bin first on PATH (so `micropython`
# resolves to the venv wrapper) and points MICROPYPATH (MicroPython's module
# search path, the site-packages analog) at ./venv-micropython/lib.

if [ "${BASH_SOURCE-}" = "$0" ]; then
    echo "You must source this script: \$ source $0" >&2
    exit 33
fi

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

# resolve the venv root whether sourced directly (scripts/) or through the
# venv-micropython/bin/activate symlink
_A_SRC="${BASH_SOURCE[0]}"
case "$_A_SRC" in
    */venv-micropython/bin/*) VIRTUAL_ENV="${_A_SRC%/bin/*}" ;;
    *)                        VIRTUAL_ENV="$(dirname "$(dirname "$_A_SRC")")/venv-micropython" ;;
esac
VIRTUAL_ENV="$(cd "$VIRTUAL_ENV" && pwd)"
export VIRTUAL_ENV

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

hash -r
