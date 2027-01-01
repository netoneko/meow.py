# `meow.py`

`meow.py` is a minimalistic non-interactive agent that ships a solitary tool, `Bash`. All code is contained in a single file and can work with either regular Python or MicroPython (with or without TLS). The client itself was built by hand.

The unit tests for this project were written by GLM-5.3-Flash using `meow.py`. Prompts for that can be seen in `prompts`.

The goal is to have a minimal but capable non-interactive coding agent and to use `micropython` to run a demo on [live.akuma.sh](https://live.akuma.sh/).

## File tools

`MEOW_TOOLS=bash+read+edit` adds two tools from `filetools.py`; without it there is only `bash`.

- `read_file(path, offset, limit)` gives lines exactly as they are and says where to go on.
- `edit_file(path, old_text, new_text)` replaces one exact text that is there once. If it is missing or there twice, the file stays as it is and the answer says why.

`edit_file` needs regular Python. On MicroPython it refuses, `read_file` works. Neither keeps the agent inside a folder: that is the job of a sandbox.

## Dependencies

`meow.py` depends on `requests` library that can be install via `mip` this way:

```python
import mip
mip.install('unittest', mpy=False)
mip.install('requests', mpy=False)
```

I used micropython statically built from source on Linux to verify that it works on [Akuma kernel](https://github.com/netoneko/akuma).

## License

BSD-2-Clause, see [LICENSE](LICENSE).
