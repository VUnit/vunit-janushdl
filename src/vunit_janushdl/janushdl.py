# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this file,
# You can obtain one at http://mozilla.org/MPL/2.0/.
#
# Copyright (c) 2014-2026, Lars Asplund lars.anders.asplund@gmail.com

"""
Interface for the JanusHDL simulator
"""

from pathlib import Path
from os import environ, makedirs
from vunit.exceptions import CompileError
from vunit.ostools import Process, write_file
from vunit.color_printer import NO_COLOR_PRINTER
from vunit.sim_if import SimulatorInterface, ListOfStringOption
from vunit.sim_if import check_executable, check_output
from vunit.vhdl_standard import VHDL
import logging
import subprocess
import sys

LOGGER = logging.getLogger(__name__)

# The extensions JanusHDL reads as Verilog or SystemVerilog; it reads other files as VHDL
VERILOG_SUFFIXES = (".v", ".vh", ".vp", ".sv", ".svh", ".svp")
SYSTEM_VERILOG_SUFFIXES = (".sv", ".svh", ".svp")


def _word(text):
    """
    One word of a file list: quoted when it holds a space or a quote or would start a comment, with `$` doubled
    so that it is not read as a variable
    """
    text = text.replace("$", "$$")
    if text == "" or any(c.isspace() for c in text) or '"' in text or text.startswith(("#", "//", "/*")):
        return '"' + text.replace('"', '""') + '"'
    return text


class JanusHDLInterface(SimulatorInterface):  # pylint: disable=abstract-method,too-many-instance-attributes
    """
    Interface for the JanusHDL simulator

    JanusHDL keeps no libraries on disk: all files are analyzed in one call into
    an analysis cache, which every simulation then loads.
    """

    name = "janushdl"
    executable = environ.get("JHDL", "jhdl")
    supports_gui_flag = True

    compile_options = [
        ListOfStringOption("janushdl.a_flags"),
    ]

    sim_options = [
        ListOfStringOption("janushdl.sim_flags"),
    ]

    @classmethod
    def from_args(cls, args, output_path, **kwargs):
        """
        Create instance from args namespace
        """
        prefix = cls.find_prefix()
        check_executable("JanusHDL", prefix, cls.executable)
        return cls(output_path=output_path, prefix=prefix, gui=args.gui)

    @classmethod
    def find_prefix_from_path(cls):
        """
        Find first valid JanusHDL toolchain prefix
        """
        return cls.find_toolchain([cls.executable])

    def __init__(self, output_path, prefix, gui=False):
        SimulatorInterface.__init__(self, output_path, gui)
        self._prefix = prefix
        self._project = None
        self._vhdl_standard = None
        self._a_flags = []
        self._valid_exit_code = True
        self._keep_going = False
        self._work_path = Path(output_path)
        self._file_list = self._work_path / "files.f"
        self._cache = self._work_path / "analysis.jcache"

    def has_valid_exit_code(self):  # pylint: disable=arguments-differ
        """
        Return if the simulation should fail with nonzero exit codes
        """
        # After analysis errors (--keep-compiling) every run exits nonzero: its test results tell
        return self._valid_exit_code and not self._keep_going

    def setup_library_mapping(self, project):  # pylint: disable=too-many-locals,too-many-branches
        """
        Check the project fits a single JanusHDL analysis and write its file list
        """
        self._project = project
        self._keep_going = False

        external = sorted(library.name for library in project.get_libraries() if library.is_external)
        if external:
            raise RuntimeError(
                f"JanusHDL cannot use external libraries {external!r}: it keeps no libraries on disk. "
                "Add their sources with add_library() instead."
            )

        source_files = project.get_files_in_compile_order(incremental=False)

        # JanusHDL tells VHDL from Verilog by the file's extension
        misread = [
            source_file.name
            for source_file in source_files
            if source_file.is_vhdl == (Path(source_file.name).suffix.lower() in VERILOG_SUFFIXES)
        ]
        if misread:
            raise RuntimeError(
                f"JanusHDL reads Verilog and SystemVerilog from {', '.join(VERILOG_SUFFIXES)} files "
                f"and VHDL from all others: rename {misread!r}"
            )

        # The newest VHDL standard for the standard packages, and each file of another its own
        vhdl_files = [source_file for source_file in source_files if source_file.is_vhdl]
        vhdl_standards = set(source_file.get_vhdl_standard() for source_file in vhdl_files)
        self._vhdl_standard = max(vhdl_standards) if vhdl_standards else VHDL.STD_2008

        # VUnit's VHDL-93 and -2002 runner ends each run with a failure report
        self._valid_exit_code = not any(
            Path(source_file.name).name == "stop_body_93-2002.vhd" for source_file in vhdl_files
        )

        def own_std(source_file):
            if not source_file.is_vhdl or source_file.get_vhdl_standard() == self._vhdl_standard:
                return []
            return ["--std", str(source_file.get_vhdl_standard())[-2:]]

        def a_flags(source_file):
            return list(source_file.compile_options.get("janushdl.a_flags", []))

        # The same analysis flags for all files are given once, on the command line; otherwise each file has its own
        all_a_flags = set(tuple(a_flags(source_file)) for source_file in source_files)
        same_a_flags = len(all_a_flags) <= 1
        self._a_flags = list(all_a_flags.pop()) if same_a_flags and all_a_flags else []

        def own_options(source_file):
            return own_std(source_file) + ([] if same_a_flags else a_flags(source_file))

        lines = self._verilog_options(source_files)
        library_name = None
        options = []
        for source_file in source_files:
            if source_file.library.name != library_name:
                library_name = source_file.library.name
                lines.append(f"library {_word(library_name)}")
            own = own_options(source_file)
            if own != options:
                options = own
                lines.append(f"--file-options {_word(' '.join(own))}")
            lines.append(_word(str(Path(source_file.name).resolve())))
        makedirs(self._work_path, exist_ok=True)
        write_file(str(self._file_list), "\n".join(lines) + "\n")

    @staticmethod
    def _verilog_options(source_files):
        """
        The Verilog files' include folders and defines, which JanusHDL takes for all of them
        """
        verilog_files = [source_file for source_file in source_files if source_file.is_any_verilog]

        include_dirs = []
        defines = {}
        for source_file in verilog_files:
            for include_dir in source_file.include_dirs:
                include_dir = str(Path(include_dir).resolve())
                if include_dir not in include_dirs:
                    include_dirs.append(include_dir)
            for name, value in source_file.defines.items():
                if defines.get(name, value) != value:
                    raise RuntimeError(
                        f"JanusHDL takes one value of each define for all Verilog files, "
                        f"found {name}={defines[name]!r} and {name}={value!r} (in {source_file.name})"
                    )
                defines[name] = value

        with_plus = [include_dir for include_dir in include_dirs if "+" in include_dir]
        with_plus += [f"{name}={value}" for name, value in defines.items() if "+" in f"{name}{value}"]
        if with_plus:
            raise RuntimeError(
                f"JanusHDL's +incdir+ and +define+ cannot take a '+' in a path or value, found {with_plus!r}"
            )

        lines = [_word(f"+incdir+{include_dir}") for include_dir in include_dirs]
        lines += [
            _word(f"+define+{name}={value}" if value != "" else f"+define+{name}") for name, value in defines.items()
        ]

        # A .v file VUnit treats as SystemVerilog: JanusHDL reads all Verilog files as SystemVerilog
        if any(
            source_file.is_system_verilog and Path(source_file.name).suffix.lower() not in SYSTEM_VERILOG_SUFFIXES
            for source_file in verilog_files
        ):
            lines.append("--sv")
        return lines

    def _analysis_command(self):
        """
        The command line part that loads the analysis, shared by compile and simulate
        """
        return (
            [
                str(Path(self._prefix) / self.executable),
                "-f",
                str(self._file_list),
                "--cache",
                str(self._cache),
                "--std",
                str(self._vhdl_standard)[-2:],
            ]
            + self._a_flags
            + (["--keep-going"] if self._keep_going else [])
        )

    def compile_source_files(self, project, printer=NO_COLOR_PRINTER, continue_on_error=False, target_files=None):
        """
        Analyze the whole project in one call into the analysis cache
        """
        if target_files is None:
            source_files = project.get_files_in_compile_order()
        else:
            source_files = project.get_minimal_file_set_in_compile_order(target_files)

        # Always run: jhdl reloads a fresh cache in milliseconds and alone knows whether it is stale
        command = self._analysis_command() + ["--analyze-only"]
        printer.write(f"Compiling {len(source_files)} changed files with JanusHDL\n")
        sys.stdout.flush()
        try:
            printer.write(check_output(command, env=self.get_env()))
        except subprocess.CalledProcessError as err:
            printer.write(f"=== Command used: ===\n{subprocess.list2cmdline(command)!s}\n\n")
            printer.write(f"=== Command output: ===\n{err.output!s}\n")
            printer.write("Compile failed\n", fg="ri")
            if continue_on_error:
                # Each test analyzes again, and its test bench runs if it does not depend on the units in error
                self._keep_going = True
                return
            raise CompileError from err

        for source_file in source_files:
            project.update(source_file)
        printer.write("Compile passed\n", fg="gi")

    def simulate(self, output_path, test_suite_name, config, elaborate_only):  # pylint: disable=unused-argument
        """
        Simulate with entity as top level using generics
        """
        # VUnit allows one architecture per test bench, which is the one JanusHDL binds
        top = config.vhdl_configuration_name or config.entity_name
        if config.vhdl_configuration_name is None and top in self._project.get_library(config.library_name).modules:
            # A Verilog test bench: JanusHDL names a module of the sources without its library
            cmd = self._analysis_command() + ["--top", top]
        else:
            cmd = self._analysis_command() + ["--top", f"{config.library_name}.{top}"]
        for name, value in config.generics.items():
            cmd += [f"-g{name}={value}"]

        level = config.vhdl_assert_stop_level
        cmd += ["--stop-level", level, "--exit-level", level]
        if config.sim_options.get("disable_ieee_warnings", False):
            cmd += ["--ieee-warnings", "off"]

        if elaborate_only:
            cmd += ["--elaborate-only"]

        wave_file = Path(output_path) / self.name / f"{config.entity_name}.jhw"
        gui = self._gui and not elaborate_only
        if gui:
            makedirs(wave_file.parent, exist_ok=True)
            cmd += ["--wave", str(wave_file)]

        cmd += config.sim_options.get("janushdl.sim_flags", [])

        print(subprocess.list2cmdline(cmd))
        status = True
        try:
            proc = Process(cmd, env=self.get_env())
            proc.consume_output()
        except Process.NonZeroExitCode:
            status = False

        if gui:
            subprocess.call([str(Path(self._prefix) / "jhdlw"), str(wave_file)])

        return status
