# CL0-Assembler (`.cl0asm`)

Mit `tests/e2e/tools/pl0test.py` lassen sich CL0-Dateien direkt in Textform schreiben. Das ist
nötig für Code, den kein Compiler erzeugt: byte-genaue Listings aus den Folien, Opcodes wie
`Pop`/`Swap`/`EndOfCode`, 16-/64-Bit-Code und kaputte Dateien.

```
; Kommentar bis Zeilenende
arch 4                     ; Wortbreite 2|4|8 (Standard 4) -> Header-Bytes 2-3
proc 1 vars 4              ; EntryProc: Prozedurnummer, Variablenbytes; Länge wird berechnet
  PushAdrVarLocal 0        ; Mnemonics aus code.h ODER outCl0, Groß-/Kleinschreibung egal
  PushValVarGlobal 0 1     ; mehrere Argumente: displ, proc
  JmpNot ende              ; Sprungziele als Label (relativ wird berechnet) ...
  Jmp -28                  ; ... oder als Zahl (dezimal/0x.., negativ erlaubt)
  PutString "a\tb\n\x41"   ; Escapes: \n \t \" \\ \xNN, UTF-8 wird übernommen
ende:
  ReturnProc
end
const 5, -1, 0x10          ; Konstanten (Größe = arch), hinter allen Prozeduren
```

Für ungültige Dateien gibt es zusätzlich:

| Direktive | Wirkung |
|---|---|
| `nprocs N` | Prozeduranzahl im Header überschreiben |
| `header b0 b1 …` | gesamten Header durch diese Bytes ersetzen (auch leer) |
| `proc N vars V len L` | falsche Prozedurlänge in `EntryProc` schreiben |
| `raw b0 b1 …` | rohe Bytes einfügen (innerhalb oder außerhalb einer Prozedur) |

Die Prozeduranzahl im Header ergibt sich aus der Zahl der `proc`-Blöcke. Ihre Reihenfolge
in der Datei bleibt so, wie sie im Quelltext steht.

```bash
python3 tests/e2e/tools/pl0test.py asm datei.cl0asm      # -> datei.cl0
python3 tests/e2e/tools/pl0test.py disasm datei.cl0      # Kontrolle mit dem Original-outCl0
```
