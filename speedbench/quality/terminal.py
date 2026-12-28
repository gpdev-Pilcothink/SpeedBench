"""Small deterministic text terminal. All paths are keys in a private dictionary."""

from __future__ import annotations

import posixpath
import re
import shlex

from .simulation import Simulation, function

HELP = """Virtual text terminal. Paths start at / and directories are implicit.
Call shell with a command string. Use one pipeline per line and quote literal arguments with single or double quotes. No expansions, globs, shell escapes, semicolons, variables or &&. Use find [dir] to list all paths sorted. Commands:
ls [dir], pwd, cat file..., echo text..., cp src dst, mv src dst, rm file...
grep [-i] [-v] [-x] literal [file], cut -d delimiter -f 1,3 [file], replace old new [file], tr from to [file]
sort [-n] [-r] [-u] [file], uniq [-c] [file], head -n N [file], tail -n N [file], wc -l [file].
Filters read their preceding pipe if no file is given. Use | between commands, > file to overwrite and >> file to append. LF text. A failed line stops the script. Only the exact final file tree is graded, ignoring one trailing newline per file. Finish as soon as the tree is correct."""


def path(value):
    if not value or len(value) > 200 or not re.fullmatch(r"[A-Za-z0-9_./-]+", value):
        raise ValueError
    return posixpath.normpath("/" + value.lstrip("/"))


def lines(rows):
    return "".join(row + "\n" for row in rows)


def count(text):
    if len(text) > 65536:
        raise ValueError
    return text


def tokenize(command):
    # Preserve quotes until pipeline parsing so cut -d '|' is a literal delimiter.
    lexer = shlex.shlex(command, posix=False, punctuation_chars="|>")
    lexer.whitespace_split = True
    lexer.commenters = ""
    tokens = list(lexer)
    if not tokens or len(tokens) > 128:
        raise ValueError
    return tokens


def unquote(word):
    return word[1:-1] if len(word) > 1 and word[0] in ("'", '"') and word[-1] == word[0] else word


class Terminal(Simulation):
    def __init__(self, item):
        super().__init__([function("shell", HELP, command="string")])
        self.files = item["files"].copy()
        self.expected = item["expected"]

    def write(self, key, text):
        if (key == "/" or len(self.files) >= 128 and key not in self.files
                or any(other.startswith(key + "/") or key.startswith(other + "/") for other in self.files)):
            raise ValueError
        if len(text) + sum(len(v) for k, v in self.files.items() if k != key) > 262144:
            raise ValueError
        self.files[key] = count(text)

    def apply(self, name, args):
        try:
            commands = args["command"].strip().splitlines()
            if not 1 <= len(commands) <= 40:
                raise ValueError
            output = ""
            for cmd in commands:
                if cmd.strip():
                    output = (output + self.pipeline(tokenize(cmd)))[:12001]
            if len(output) > 12000:
                output = output[:12000] + "\n[truncated]"
            return {"status": 0, "stdout": output}
        except (ValueError, KeyError, IndexError, OverflowError):
            return {"status": 1, "error": "Check the virtual command, arguments, paths and file sizes."}

    def pipeline(self, tokens):
        redirect = tokens[-2:] if len(tokens) > 2 and tokens[-2] in (">", ">>") else None
        if redirect:
            tokens = tokens[:-2]
        if any(t in (">", ">>") for t in tokens):
            raise ValueError
        data = ""
        for _ in range(12):
            pos = tokens.index("|") if "|" in tokens else len(tokens)
            if not pos:
                raise ValueError
            data = count(self.command(tokens[0], [unquote(t) for t in tokens[1:pos]], data))
            if pos == len(tokens):
                if redirect:
                    target = path(unquote(redirect[1]))
                    self.write(target, (self.files.get(target, "") if redirect[0] == ">>" else "") + data)
                    return ""
                return data
            tokens = tokens[pos + 1:]
        raise ValueError

    def command(self, op, args, data):
        def read():
            if len(args) > 1:
                raise ValueError
            return self.files[path(args[0])] if args else data

        def flags(options):
            selected = set()
            while args and args[0] in options:
                selected.add(args.pop(0))
            return selected

        if op == "pwd" and not args:
            return "/\n"
        if op in ("ls", "find") and len(args) <= 1:
            root = path(args[0] if args else "/").rstrip("/") + "/"
            names = [k for k in self.files if k.startswith(root)]
            if op == "ls":
                names = {k[len(root):].split("/")[0] for k in names}
            return lines(sorted(names))
        if op == "echo":
            return " ".join(args) + "\n"
        if op == "cat" and args:
            result = ""
            for src in args:
                result = count(result + self.files[path(src)])
            return result
        if op in ("cp", "mv") and len(args) == 2:
            src, dest = map(path, args)
            self.write(dest, self.files[src])
            if op == "mv" and src != dest:
                del self.files[src]
            return ""
        if op == "rm" and args:
            for src in args:
                del self.files[path(src)]
            return ""
        if op == "grep":
            opts = flags(("-i", "-v", "-x"))
            pattern = args.pop(0)
            def match(row):
                a, b = (pattern.casefold(), row.casefold()) if "-i" in opts else (pattern, row)
                return (a == b if "-x" in opts else a in b) != ("-v" in opts)
            return lines(row for row in read().splitlines() if match(row))
        if op == "sort":
            opts = flags(("-n", "-r", "-u"))
            rows = read().splitlines()
            if "-u" in opts:
                rows = list(dict.fromkeys(rows))
            key = (lambda row: float(row.split()[0])) if "-n" in opts else None
            return lines(sorted(rows, key=key, reverse="-r" in opts))
        if op == "uniq":
            opts = flags(("-c",))
            from itertools import groupby
            return lines(f"{len(list(g))} {r}" if opts else r for r, g in groupby(read().splitlines()))
        if op in ("head", "tail") and args.pop(0) == "-n":
            limit = int(args.pop(0))
            rows = read().splitlines()
            if limit < 0:
                raise ValueError
            return lines(rows[:limit] if op == "head" else rows[len(rows)-min(len(rows), limit):])
        if op == "wc" and args.pop(0) == "-l":
            return str(len(read().splitlines())) + "\n"
        if op in ("tr", "replace"):
            old, new = args.pop(0), args.pop(0)
            raw = read()
            if not old or len(new) > 128:
                raise ValueError
            if op == "tr":
                return raw.translate(str.maketrans(old, new))
            if len(raw) + raw.count(old) * (len(new) - len(old)) > 65536:
                raise ValueError
            return raw.replace(old, new)
        if op == "cut" and args.pop(0) == "-d":
            sep = args.pop(0)
            if len(sep) != 1 or args.pop(0) != "-f":
                raise ValueError
            fields = [int(v) - 1 for v in args.pop(0).split(",")]
            if min(fields) < 0 or len(fields) > 16:
                raise ValueError
            result = []
            for row in read().splitlines():
                cols = row.split(sep)
                result.append(sep.join(cols[i] for i in fields if i < len(cols)) if sep in row else row)
            return lines(result)
        raise ValueError

    def success(self):
        return (self.files.keys() == self.expected.keys() and
                all(value.removesuffix("\n") == self.expected[key].removesuffix("\n")
                    for key, value in self.files.items()))
