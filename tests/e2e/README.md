# E2E-Tests der CL0-VM

Die Tests starten das fertige VM-Binary mit einer `.cl0`-Datei und vergleichen stdout und
Exit-Code. Für `cargo test` werden weder Python noch Java noch die Original-VM benötigt.
Die `.cl0`-Dateien liegen fertig im Repository.

```bash
cargo test --test e2e                       # alle E2E-Tests
cargo test --test e2e -- beck/              # nur eine Gruppe
cargo test --test e2e -- "t3 :: gleich"     # einzelner Fall
PL0_VM=/pfad/zu/anderer-vm cargo test --test e2e   # andere VM testen
```

## Aufbau

```
tests/e2e.rs                 Test-Harness (libtest-mimic, ein Test pro Fall)
tests/e2e/programs/
  beck/      Original-Testprogramme von Prof. Beck (src/PL0/), unverändert
  lecture/   Beispiele der VM-Folien (Folien 11–19), CL0 byte-genau aus den Listings
  language/  eigene Sprachtests (Arithmetik, Prozeduren, Rekursion, Ein-/Ausgabe …)
  vm/        einzelne Opcodes und VM-Details, die kein Compiler erzeugt
  arch/      16- und 64-Bit-Code
  format/    ungültige CL0-Dateien
  cli/       Kommandozeile der Rust-VM (-a, -d, --help, Dateinamen)
tests/e2e/docs/PL0.md        Sprache, CL0-Format, Befehle, Semantik der Original-VM
tests/e2e/docs/CL0ASM.md     Syntax des CL0-Assemblers
tests/e2e/tools/pl0test.py   Testdaten erzeugen und gegen die Original-VM prüfen
```

Jedes Testprogramm besteht aus:

| Datei | Zweck |
|---|---|
| `name.pl0` oder `name.cl0asm` | dokumentierte Quelle (Pflicht) |
| `name.compat.pl0` | optional: wird statt `name.pl0` kompiliert, wenn das Original den Beleg-Compiler nicht passiert. Der Grund steht unter `compile:` im `.test` |
| `name.cl0` | der getestete Bytecode (Pflicht, im Repo eingecheckt) |
| `name.test` | Beschreibung und Testfälle (Pflicht) |

Gibt es eine `.cl0asm`, ist sie die Quelle der `.cl0`. Die `.pl0` dient dann nur zur
Dokumentation (z. B. bei den Folienbeispielen). Ein Strukturtest prüft, dass zu jedem Programm
alle Dateien vorhanden sind.

## Format der `.test`-Dateien

```
# Kommentar
description: Was das Programm prüft (Pflicht)
source: Herkunft (optional)
compile: Hinweis zur Übersetzung (optional)
r24: same | differs – Grund | skip – Grund     (optional, Standard: same)

=== Name des Falls
args: --debug {cl0}        # optional; {cl0} = Pfad der .cl0, {cl0-stem} = ohne Endung
exit: success              # success (Standard) | failure (Exit-Code ≠ 0) | any | <Zahl>
timeout: 10                # Sekunden (Standard 10), danach gilt der Fall als Endlosschleife
stdin-no-newline: yes      # letztes '\n' der Eingabe weglassen
r24: …                     # wie oben, nur für diesen Fall
--- stdin
5
--- stdout                 # exakter Vergleich
4
--- stdout-prefix          # stdout muss so beginnen
--- stdout-contains        # jede Zeile muss irgendwo in stdout vorkommen
--- stdout-not-contains    # keine stdout-Zeile darf (getrimmt) so lauten
```

* Ein Block reicht bis zur nächsten `---`/`===`-Zeile. Leerzeilen am Blockende werden ignoriert.
  Soll die Ausgabe wirklich mit einer Leerzeile enden, den Block mit `--- end` abschließen.
* Ohne `--- stdin` bekommt die VM eine leere Eingabe (sofort EOF).
* Zusätzlich gilt immer: Die VM darf **nicht paniken** (`panicked at` auf stderr) und muss
  innerhalb des Timeouts enden.
* Die VM läuft mit `LANG=LC_ALL=en_US.UTF-8`, ihre Meldungen sind also englisch.

## Neuen Test anlegen

1. `tests/e2e/programs/<gruppe>/<name>.pl0` (mit `//`-Kommentaren) oder `.cl0asm` schreiben.
2. `python3 tests/e2e/tools/pl0test.py build <name>` erzeugt die `.cl0`.
3. `<name>.test` schreiben. Die erwartete Ausgabe **von Hand herleiten**, nicht von der
   Rust-VM übernehmen.
4. `python3 tests/e2e/tools/pl0test.py r24 <name>` gleicht die Erwartung mit der Original-VM ab.
   Weicht die Original-VM begründet ab (Absturz, offensichtlicher Bug), den Fall mit
   `r24: differs – Grund` markieren.
5. `cargo test --test e2e`.

### Beleg-Compiler

`pl0test.py build` übersetzt `.pl0` mit dem Kotlin/ANTLR-Compiler aus dem Compilerbau-Beleg
(`PL0_COMPILER_DIR`, Standard `~/Dokumente/Studiumszeug/Bachelor/S3/Compilerbau/Beleg`, benötigt
`java` und eine kotlin-stdlib aus `~/.m2` oder `KOTLIN_STDLIB`). Bekannte Eigenheiten, die man
beim Schreiben von Tests umgehen muss:

* **Rechtsassoziativ:** `10 - 3 - 2` ergibt 9, `100 / 10 / 5` ergibt 50. Ketten gleichrangiger
  Operatoren deshalb immer klammern: `(10 - 3) - 2`.
* **`a-1` ohne Leerzeichen** wird als `a` `-1` gelesen und ist ein Syntaxfehler. `a - 1` schreiben.
* **Bezeichner sind case-sensitiv** (im Original nicht).
* **Main-Konstanten in Prozeduren** werden falsch übersetzt (als `PushValVarMain`).
* Der Compiler erzeugt nur 32-Bit-Code. 16/64 Bit gibt es nur über `.cl0asm`.

### Original-VM

`pl0test.py r24` lädt `r24.c`, `code.h` und `outCl0.c` von Prof. Becks Server nach
`target/pl0-reference/` (nicht im Repo) und baut daraus `r2416`, `r2432`, `r2464` und `outCl0`.
Danach führt es jeden Testfall mit der passenden Wortbreite aus. Dabei gilt: r24 endet bei
Erfolg mit Exit-Code 1 und bei geordneten Fehlern mit 255. Ein Absturz durch ein Signal zählt
nicht als geordneter Fehler. Fälle mit `args:` (CLI der Rust-VM) werden übersprungen.
