# vunit-janushdl

A VUnit package providing support for [JanusHDL](https://que.no/janushdl).

## Overview

Adds a simulator interface for [JanusHDL](https://que.no/janushdl) (`jhdl`), selected with `VUNIT_SIMULATOR=janushdl`.

## Installation

```bash
pip install vunit-janushdl
```

## Adding vunit-janushdl to a VUnit Project

The `vunit-janushdl` package is added to a VUnit project by calling the `add_package` method from the VUnit
run script. See example below.

```python
from vunit import VUnit

vu = VUnit.from_argv()

# Note that a simulator package must be added before any method calls depending on it, for example add_vhdl_builtins.
vu.add_package("vunit-janushdl", allow_setup=True)

vu.add_vhdl_builtins()
```

## How it works

### Library Cache

JanusHDL keeps no libraries on disk. So the interface doesn't compile file by file:

- **Compile:** it writes the whole project, in compile order, to one `-f` file list with `library` lines. It then runs `jhdl --analyze-only` once, with `--cache` pointing to an analysis cache under the output path. This step always runs, even when VUnit sees no changed files: jhdl reloads an up-to-date cache in milliseconds, so jhdl alone decides whether the cache is stale.
- **Simulate:** each test runs `jhdl` with the same file list, cache and analysis flags, plus `--top lib.entity`, `-g` generics and `--stop-level`/`--exit-level` set to `vhdl_assert_stop_level`. Test runs only read the cache, so parallel tests can share it.
- **`--elaborate`:** adds `--elaborate-only`: each test bench is analyzed and elaborated, and not run.
- **`--keep-compiling`:** when the analysis fails, each test runs with `--keep-going`: a test bench that does not depend on the units in error still runs, and its result comes from VUnit's results file (the exit code reports the failed analysis).
- **`--gui`:** records `--wave` and opens the result in `jhdlw`.
- **Options:** `janushdl.a_flags` (compile) and `janushdl.sim_flags` (sim).

### Mixed languages, standards and flags

- **VHDL, Verilog and SystemVerilog** files all go in the one file list, each under its library. JanusHDL tells them apart by extension: `.v`, `.vh`, `.vp`, `.sv`, `.svh` and `.svp` are Verilog or SystemVerilog, other files VHDL.
- **Verilog include directories and defines** are given once, as `+incdir+` and `+define+`, for all Verilog files: two files that give the same define different values are an error. A Verilog file VUnit treats as SystemVerilog (`file_type="systemverilog"`) without a SystemVerilog extension adds `--sv`, which reads every Verilog file as SystemVerilog.
- **Mixed VHDL standards:** `--std` is the newest standard among the files (that of the standard packages); each file of another standard is analyzed as its own with a `--file-options "--std 93"` line before it.
- **`janushdl.a_flags`:** when all files have the same flags, they are given once on the command line, as any flags. When they differ, each file gets its own with a `--file-options` line before it; a file can have `--psl` and `--std VERSION` of its own, and jhdl says so for other flags.

### Fails early, with a clear message, on

- External libraries: JanusHDL keeps no libraries on disk; add their sources with `add_library()`.
- A Verilog file whose extension JanusHDL reads as VHDL (`.vo`, `.vams`), or a VHDL file with a Verilog extension: rename it.
- A Verilog include directory, or a define's name or value, with a `+` in it.
- The Python bridge fails at setup with VUnit's existing message, since no foreign interface is supported.

### Testing

Mixed languages, per-file flags and standards, `--elaborate` and `--keep-compiling` (Windows x86-64):

- All `vunit/vhdl/*/run.py` suites except `python`: 1338 of 1338 pass (JanusHDL 0.40.0).
- `tests/acceptance/artificial/vhdl/run.py --elaborate`: the result `test_artificial_elaborate_only` expects.
- `tests/acceptance/artificial/verilog/run.py`: the results `test_artificial_verilog` expects, with JanusHDL 0.40.0. This needs JanusHDL 0.31.0 or later, for `$stop` in a function (the SystemVerilog runner's `cleanup()`), `$error` at the stop level stopping the run at once, and VHDL test benches that no longer run a project's SystemVerilog test benches beside them.
- A mixed project: a VHDL-2008 test bench using Verilog and SystemVerilog modules with an include directory and a define, a VHDL-93 file, a file with `--psl` of its own, a SystemVerilog test bench, and a broken library with and without `--keep-compiling`.

The first version (JanusHDL 0.7.0, Linux x86-64):

- All `vunit/vhdl/*/run.py` suites except `python` pass: 1323 of 1323 (check, com, data_types, dictionary, logging, path, random, run, string_ops, verification_components).
- The analysis cache's SHA-256 is unchanged after a `-p 8` run of the `check` suite, and again after touching a source file, so test runs never rewrite the cache.
