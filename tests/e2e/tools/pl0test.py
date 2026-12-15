#!/usr/bin/env python3
"""Hilfswerkzeug für die CL0-E2E-Tests (nur zum Erzeugen/Prüfen der Testdaten nötig,
`cargo test` selbst braucht weder Python noch Java noch die Original-VM).

Unterbefehle:

  build [--force] [NAME...]
      Erzeugt die .cl0-Dateien unter tests/e2e/programs neu:
        * <name>.cl0asm  -> mit dem eingebauten CL0-Assembler (siehe tests/e2e/docs/CL0ASM.md)
        * <name>.pl0     -> mit dem Beleg-Compiler (Kotlin/ANTLR); existiert
                            <name>.compat.pl0, wird stattdessen diese Datei übersetzt.
      Ohne --force werden nur fehlende .cl0-Dateien erzeugt.
      Der Beleg-Compiler wird über PL0_COMPILER_DIR gefunden (Ordner mit out/ und libs/),
      die kotlin-stdlib über KOTLIN_STDLIB (Standard: neueste in ~/.m2).

  asm FILE.cl0asm [OUT.cl0]
      Einzelne Datei assemblieren.

  r24 [NAME...]
      Lädt die Original-VM (r24.c, code.h, outCl0.c von Prof. Beck) nach
      target/pl0-reference/, baut r2416/r2432/r2464 + outCl0 und vergleicht jede
      Testerwartung mit der Ausgabe der Original-VM. Fälle mit `r24: differs ...`
      oder `r24: skip ...` werden entsprechend behandelt.

  disasm FILE.cl0
      Disassembliert mit dem Original-outCl0 (muss vorher per `r24` gebaut sein).
"""

import glob
import os
import re
import shutil
import struct
import subprocess
import sys
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
PROGRAMS = os.path.join(ROOT, "tests", "e2e", "programs")
REF_DIR = os.path.join(ROOT, "target", "pl0-reference")
REF_URL = "https://www.informatik.htw-dresden.de/~beck/Compiler/src/2024/"

# --------------------------------------------------------------------------------------
# Opcodes (code.h, Prof. Beck 2024). Namen aus code.h und aus outCl0 sind beide erlaubt.
# Argumenttypen: "s" = 2-Byte-Short, "l" = Sprungziel (Label oder Zahl), "str" = String
# --------------------------------------------------------------------------------------
OPCODES = [
    (0x00, ["puValVrLocl", "PushValVarLocal"], "s"),
    (0x01, ["puValVrMain", "PushValVarMain"], "s"),
    (0x02, ["puValVrGlob", "PushValVarGlobal", "PushValVarGobal"], "ss"),
    (0x03, ["puAdrVrLocl", "PushAdrVarLocal"], "s"),
    (0x04, ["puAdrVrMain", "PushAdrVarMain"], "s"),
    (0x05, ["puAdrVrGlob", "PushAdrVarGlobal", "PushAdrVarGobal"], "ss"),
    (0x06, ["puConst", "PushConst"], "s"),
    (0x07, ["storeVal", "StoreVal"], ""),
    (0x08, ["putVal", "PutVal"], ""),
    (0x09, ["getVal", "GetVal"], ""),
    (0x0A, ["vzMinus", "VzMinus"], ""),
    (0x0B, ["odd", "Odd"], ""),
    (0x0C, ["OpAdd", "Add"], ""),
    (0x0D, ["OpSub", "Sub"], ""),
    (0x0E, ["OpMult", "Mul"], ""),
    (0x0F, ["OpDiv", "Div"], ""),
    (0x10, ["cmpEQ", "CmpEqual"], ""),
    (0x11, ["cmpNE", "CmpNotEqual"], ""),
    (0x12, ["cmpLT", "CmpLessThen"], ""),
    (0x13, ["cmpGT", "CmpGreaterThen"], ""),
    (0x14, ["cmpLE", "CmpLessEqual"], ""),
    (0x15, ["cmpGE", "CmpGreaterEqual", "CmpGeaterEqual"], ""),
    (0x16, ["call", "Call"], "s"),
    (0x17, ["retProc", "ReturnProc"], ""),
    (0x18, ["jmp", "Jmp"], "l"),
    (0x19, ["jnot", "JmpNot"], "l"),
    (0x1A, ["entryProc", "EntryProc"], "sss"),
    (0x1B, ["putStrg", "PutString"], "str"),
    (0x1C, ["pop", "Pop"], ""),
    (0x1D, ["swap", "Swap"], ""),
    (0x1E, ["EndOfCode"], ""),
    (0x1F, ["put", "Put"], ""),
    (0x20, ["get", "Get"], ""),
    (0x21, ["OpAddAddr", "AddAddr"], ""),
]
MNEMONICS = {name.lower(): (code, args) for code, names, args in OPCODES for name in names}


class AsmError(Exception):
    pass


def parse_int(tok):
    tok = tok.strip()
    neg = tok.startswith("-")
    if neg:
        tok = tok[1:]
    val = int(tok, 16) if tok.lower().startswith("0x") else int(tok)
    return -val if neg else val


def short(val):
    if not -0x8000 <= val <= 0xFFFF:
        raise AsmError(f"Wert passt nicht in 2 Byte: {val}")
    return struct.pack("<H", val & 0xFFFF)


def parse_string(rest):
    m = re.fullmatch(r'"((?:[^"\\]|\\.)*)"', rest.strip())
    if not m:
        raise AsmError(f"String in Anführungszeichen erwartet: {rest}")
    out = bytearray()
    s = m.group(1)
    i = 0
    while i < len(s):
        c = s[i]
        if c == "\\":
            n = s[i + 1]
            if n == "n":
                out += b"\n"; i += 2
            elif n == "t":
                out += b"\t"; i += 2
            elif n in '"\\':
                out += n.encode(); i += 2
            elif n == "x":
                out.append(int(s[i + 2:i + 4], 16)); i += 4
            else:
                raise AsmError(f"unbekanntes Escape \\{n}")
        else:
            out += c.encode("utf-8"); i += 1
    return bytes(out)


def strip_comment(line):
    # ';' leitet einen Kommentar ein, außer innerhalb eines Strings
    in_str = False
    esc = False
    for i, c in enumerate(line):
        if esc:
            esc = False
        elif c == "\\" and in_str:
            esc = True
        elif c == '"':
            in_str = not in_str
        elif c == ";" and not in_str:
            return line[:i]
    return line


def assemble(text):
    """CL0-Assembler, Syntax siehe tests/e2e/docs/CL0ASM.md."""
    arch = 4
    nprocs_override = None
    header_override = None
    # Liste von Items: ("raw", bytes) | ("proc", dict)
    items = []
    cur = None
    consts = []

    for lineno, raw_line in enumerate(text.splitlines(), 1):
        line = strip_comment(raw_line).strip()
        if not line:
            continue
        try:
            if line.endswith(":") and re.fullmatch(r"[A-Za-z_][\w.]*:", line):
                if cur is None:
                    raise AsmError("Label außerhalb einer Prozedur")
                cur["labels"][line[:-1]] = len(cur["code"])
                continue
            word, _, rest = line.partition(" ")
            rest = rest.strip()
            w = word.lower()
            if w == "arch":
                arch = parse_int(rest)
            elif w == "nprocs":
                nprocs_override = parse_int(rest)
            elif w == "header":
                header_override = bytes(parse_int(t) & 0xFF for t in rest.replace(",", " ").split())
            elif w == "proc":
                if cur is not None:
                    raise AsmError("verschachteltes 'proc' (fehlt 'end'?)")
                toks = rest.split()
                p = {"num": parse_int(toks[0]), "vars": 0, "len": None, "code": bytearray(),
                     "labels": {}, "fixups": [], "line": lineno}
                i = 1
                while i < len(toks):
                    key = toks[i].lower()
                    if key not in ("vars", "len"):
                        raise AsmError(f"unbekannte proc-Option {toks[i]}")
                    p[key] = parse_int(toks[i + 1])
                    i += 2
                cur = p
                items.append(("proc", p))
            elif w == "end":
                if cur is None:
                    raise AsmError("'end' ohne 'proc'")
                cur = None
            elif w == "const":
                for tok in rest.replace(",", " ").split():
                    consts.append(parse_int(tok))
            elif w == "raw":
                data = bytes(parse_int(t) & 0xFF for t in rest.replace(",", " ").split())
                if cur is not None:
                    cur["code"] += data
                else:
                    items.append(("raw", data))
            elif w in MNEMONICS:
                if cur is None:
                    raise AsmError(f"Befehl {word} außerhalb einer Prozedur")
                code, argspec = MNEMONICS[w]
                cur["code"].append(code)
                if argspec == "str":
                    cur["code"] += parse_string(rest) + b"\0"
                    continue
                args = [a for a in rest.replace(",", " ").split()] if rest else []
                if len(args) != len(argspec):
                    raise AsmError(f"{word} erwartet {len(argspec)} Argument(e), bekam {len(args)}")
                for spec, a in zip(argspec, args):
                    if spec == "l" and not re.fullmatch(r"-?(0x)?[0-9a-fA-F]+", a):
                        cur["fixups"].append((len(cur["code"]), a, lineno))
                        cur["code"] += b"\0\0"
                    else:
                        cur["code"] += short(parse_int(a))
            else:
                raise AsmError(f"unbekannter Befehl/Direktive '{word}'")
        except (AsmError, ValueError, IndexError) as e:
            raise AsmError(f"Zeile {lineno}: {e}") from None

    if cur is not None:
        raise AsmError(f"Prozedur ab Zeile {cur['line']} nicht mit 'end' abgeschlossen")

    out = bytearray()
    procs = [p for kind, p in items if kind == "proc"]
    nprocs = len(procs) if nprocs_override is None else nprocs_override
    out += header_override if header_override is not None else short(nprocs) + short(arch)
    for kind, item in items:
        if kind == "raw":
            out += item
            continue
        p = item
        code = p["code"]
        for pos, label, lineno in p["fixups"]:
            if label not in p["labels"]:
                raise AsmError(f"Zeile {lineno}: unbekanntes Label {label}")
            # Sprünge sind relativ zum Befehl NACH dem Sprung; Codepositionen hier ohne
            # den 7-Byte-EntryProc-Kopf, das hebt sich bei der Differenz auf.
            code[pos:pos + 2] = short(p["labels"][label] - (pos + 2))
        length = p["len"] if p["len"] is not None else len(code) + 7
        out += bytes([0x1A]) + short(length) + short(p["num"]) + short(p["vars"]) + code
    fmt = {2: "<h", 4: "<i", 8: "<q"}.get(arch)
    for c in consts:
        if fmt is None:
            raise AsmError(f"Konstanten bei ungültiger Architektur {arch} nicht möglich")
        out += struct.pack(fmt, c)
    return bytes(out)


# --------------------------------------------------------------------------------------
# Testdatei-Parser (Format siehe tests/e2e/README.md) – muss zu tests/e2e.rs passen
# --------------------------------------------------------------------------------------
def parse_test_file(path):
    header = {}
    cases = []
    cur = None
    block = None
    with open(path, encoding="utf-8") as f:
        lines = f.read().split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    for line in lines:
        if line.startswith("=== "):
            cur = {"name": line[4:].strip(), "meta": {}, "blocks": {}, "explicit_end": set()}
            cases.append(cur)
            block = None
        elif line.strip() == "--- end" and cur is not None:
            # explizites Blockende: Leerzeilen davor gehören zum Block
            if block is not None:
                cur["explicit_end"].add(block)
            block = None
        elif line.startswith("--- ") and cur is not None:
            block = line[4:].strip()
            cur["blocks"][block] = []
        elif block is not None:
            cur["blocks"][block].append(line)
        elif line.startswith("#") or not line.strip():
            continue
        else:
            key, _, val = line.partition(":")
            (cur["meta"] if cur else header)[key.strip()] = val.strip()
    for c in cases:
        for k, v in c["blocks"].items():
            if k not in c["explicit_end"]:
                while v and not v[-1].strip():
                    v.pop()
        c["blocks"] = {k: "".join(l + "\n" for l in v) for k, v in c["blocks"].items()}
    return header, cases


# --------------------------------------------------------------------------------------
# build
# --------------------------------------------------------------------------------------
def beleg_classpath():
    d = os.environ.get("PL0_COMPILER_DIR",
                       os.path.expanduser("~/Dokumente/Studiumszeug/Bachelor/S3/Compilerbau/Beleg"))
    stdlib = os.environ.get("KOTLIN_STDLIB")
    if not stdlib:
        cands = sorted(glob.glob(os.path.expanduser(
            "~/.m2/repository/org/jetbrains/kotlin/kotlin-stdlib/*/kotlin-stdlib-*[0-9].jar")),
            key=lambda p: [int(x) if x.isdigit() else x for x in re.split(r"[.-]", os.path.basename(p))])
        if not cands:
            sys.exit("kotlin-stdlib nicht gefunden, KOTLIN_STDLIB setzen")
        stdlib = cands[-1]
    jars = glob.glob(os.path.join(d, "libs", "antlr-*-complete.jar"))
    classes = os.path.join(d, "out", "production", "Beleg")
    if not jars or not os.path.isdir(classes):
        sys.exit(f"Beleg-Compiler nicht gefunden in {d} (PL0_COMPILER_DIR setzen)")
    return os.pathsep.join([classes, jars[0], stdlib])


def compile_pl0(src, dst, cp):
    # relative Pfade + cwd, der Compiler gibt den Zielpfad relativ zu "." aus
    r = subprocess.run(["java", "-cp", cp, "dev.antonio.compilerbau.MainKt",
                        os.path.basename(src), os.path.relpath(dst, os.path.dirname(src))],
                       capture_output=True, text=True, cwd=os.path.dirname(src))
    if r.returncode != 0 or not os.path.exists(dst) or "error" in (r.stderr + r.stdout).lower() \
            or "Problem" in r.stderr:
        raise RuntimeError(f"Kompilieren von {src} fehlgeschlagen:\n{r.stdout}{r.stderr}")


def all_test_files(names):
    files = sorted(glob.glob(os.path.join(PROGRAMS, "**", "*.test"), recursive=True))
    if names:
        files = [f for f in files if any(n in os.path.relpath(f, PROGRAMS) for n in names)]
    return files


def cmd_build(args):
    force = "--force" in args
    names = [a for a in args if not a.startswith("--")]
    cp = None
    for t in all_test_files(names):
        base = t[:-len(".test")]
        dst = base + ".cl0"
        if os.path.exists(dst) and not force:
            continue
        rel = os.path.relpath(dst, ROOT)
        if os.path.exists(base + ".cl0asm"):
            with open(base + ".cl0asm", encoding="utf-8") as f:
                data = assemble(f.read())
            with open(dst, "wb") as f:
                f.write(data)
            print(f"asm      {rel} ({len(data)} Bytes)")
        elif os.path.exists(base + ".pl0"):
            src = base + ".compat.pl0" if os.path.exists(base + ".compat.pl0") else base + ".pl0"
            cp = cp or beleg_classpath()
            compile_pl0(src, dst, cp)
            print(f"compile  {rel} ({os.path.getsize(dst)} Bytes) aus {os.path.basename(src)}")
        else:
            print(f"WARNUNG: {os.path.relpath(t, ROOT)} hat weder .cl0asm noch .pl0 als Quelle")


def cmd_asm(args):
    src = args[0]
    dst = args[1] if len(args) > 1 else re.sub(r"\.cl0asm$", "", src) + ".cl0"
    with open(src, encoding="utf-8") as f:
        data = assemble(f.read())
    with open(dst, "wb") as f:
        f.write(data)
    print(f"{dst}: {len(data)} Bytes")


# --------------------------------------------------------------------------------------
# r24: Vergleich mit der Original-VM
# --------------------------------------------------------------------------------------
def build_reference():
    os.makedirs(REF_DIR, exist_ok=True)
    for name in ["r24.c", "code.h", "outCl0.c", "semrdata16.h", "semrdata32.h", "semrdata64.h"]:
        p = os.path.join(REF_DIR, name)
        if not os.path.exists(p):
            print(f"lade {REF_URL}{name}")
            urllib.request.urlretrieve(REF_URL + name, p)
    # debug.h fehlt im 2024-Ordner; Debug-Ausgaben werden nicht benötigt
    with open(os.path.join(REF_DIR, "debug.h"), "w") as f:
        f.write("#define DEBUG_STR(x)\n#define DEBUG_INT(x)\n")
    for bits in (16, 32, 64):
        exe = os.path.join(REF_DIR, f"r24{bits}")
        if not os.path.exists(exe):
            shutil.copy(os.path.join(REF_DIR, f"semrdata{bits}.h"), os.path.join(REF_DIR, "semrtype.h"))
            subprocess.run(["cc", "-O0", "-w", "-o", exe, "r24.c"], cwd=REF_DIR, check=True)
    exe = os.path.join(REF_DIR, "outCl0")
    if not os.path.exists(exe):
        subprocess.run(["cc", "-O0", "-w", "-o", exe, "outCl0.c"], cwd=REF_DIR, check=True)


def r24_matches(case, out, code):
    """Prüft eine Ausgabe der Original-VM gegen die Erwartung eines Testfalls.
    r24 beendet sich bei Erfolg mit `return OK` (= Exit-Code 1!), bei Fehlern mit
    exit(-1) (= 255) oder durch ein Signal (negativer returncode)."""
    b = case["blocks"]
    exit_ = case["meta"].get("exit", "success")
    if code is None:
        return False  # Timeout
    if exit_ == "success" and code not in (0, 1):
        return False
    # Absturz durch Signal (code < 0) zählt wie bei der Rust-VM nicht als geordneter Fehler
    if exit_ == "failure" and code != 255:
        return False
    if exit_ not in ("success", "failure", "any") and code != int(exit_):
        return False
    if "stdout" in b and out != b["stdout"]:
        return False
    if "stdout-prefix" in b and not out.startswith(b["stdout-prefix"]):
        return False
    for n in b.get("stdout-contains", "").splitlines():
        if n and n not in out:
            return False
    for n in b.get("stdout-not-contains", "").splitlines():
        if n and any(l.strip() == n for l in out.splitlines()):
            return False
    return True


def cmd_r24(args):
    build_reference()
    ok = differs = skipped = failed = 0
    for t in all_test_files(args):
        base = t[:-len(".test")]
        cl0 = base + ".cl0"
        header, cases = parse_test_file(t)
        with open(cl0, "rb") as f:
            arch = f.read(4)[2:3]
        bits = {b"\x02": 16, b"\x04": 32, b"\x08": 64}.get(arch, 32)
        for c in cases:
            label = f"{os.path.relpath(base, PROGRAMS)} :: {c['name']}"
            r24 = c["meta"].get("r24", header.get("r24", "same"))
            if "args" in c["meta"]:
                r24 = "skip – Kommandozeilentest der Rust-VM"
            if r24.startswith("skip"):
                skipped += 1
                print(f"skip     {label}  ({r24[4:].strip(' :-')})")
                continue
            stdin = c["blocks"].get("stdin", "")
            if c["meta"].get("stdin-no-newline") == "yes":
                stdin = stdin.removesuffix("\n")
            code = None
            try:
                r = subprocess.run([os.path.join(REF_DIR, f"r24{bits}"), cl0], input=stdin.encode(),
                                   capture_output=True, timeout=10)
                out = r.stdout.decode("utf-8", "replace")
                code = r.returncode
            except subprocess.TimeoutExpired:
                out = "<timeout>"
            same = r24_matches(c, out, code)
            if r24.startswith("differs"):
                if same:
                    failed += 1
                    print(f"UNERWARTET GLEICH {label}: als 'differs' markiert, r24 liefert aber die Erwartung")
                else:
                    differs += 1
                    print(f"differs  {label}  ({r24[7:].strip(' :-')})")
            elif same:
                ok += 1
            else:
                failed += 1
                print(f"FEHLER   {label}\n--- erwartet\n{expected}--- r24{bits}\n{out}")
    print(f"\n{ok} gleich, {differs} dokumentiert abweichend, {skipped} übersprungen, {failed} Fehler")
    sys.exit(1 if failed else 0)


def cmd_disasm(args):
    build_reference()
    subprocess.run([os.path.join(REF_DIR, "outCl0"), args[0]])


def main():
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(__doc__)
        return
    cmd, args = sys.argv[1], sys.argv[2:]
    {"build": cmd_build, "asm": cmd_asm, "r24": cmd_r24, "disasm": cmd_disasm}[cmd](args)


if __name__ == "__main__":
    try:
        main()
    except (AsmError, RuntimeError) as e:
        sys.exit(f"Fehler: {e}")
