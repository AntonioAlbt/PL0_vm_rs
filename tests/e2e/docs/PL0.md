# PL/0, CL0-Format und VM-Semantik

Referenz für die E2E-Tests. Maßgeblich sind (in dieser Reihenfolge):

1. die Original-VM `r24.c` + `code.h` von Prof. Beck (HTW Dresden, 2024):
   <https://www.informatik.htw-dresden.de/~beck/Compiler/src/2024/>
2. die Folien „10. PL/0-Virtuelle Maschine“ und „Übung PL/0“ (Prof. Mosler) von OPAL
3. die Testprogramme unter <https://www.informatik.htw-dresden.de/~beck/Compiler/src/PL0/>

Wo die Original-VM offensichtlich fehlerhaft ist (Abstürze, Lesen freigegebenen Speichers),
erwarten die Tests das korrekte Verhalten. Solche Stellen sind im `.test` mit
`r24: differs – <Grund>` markiert.

## Sprache

Grammatik (Wirth, Folie 5 der Übung):

```
program    = block "." ;
block      = [ "const" ident "=" number { "," ident "=" number } ";" ]
             [ "var" ident { "," ident } ";" ]
             { "procedure" ident ";" block ";" } statement ;
statement  = [ ident ":=" expression | "call" ident
             | "?" ident | "!" expression
             | "begin" statement { ";" statement } "end"
             | "if" condition "then" statement
             | "while" condition "do" statement ] ;
condition  = "odd" expression
           | expression ( "=" | "#" | "<" | "<=" | ">" | ">=" ) expression ;
expression = [ "+" | "-" ] term { ( "+" | "-" ) term } ;
term       = factor { ( "*" | "/" ) factor } ;
factor     = ident | number | "(" expression ")" ;
```

Erweiterungen aus dem Praktikum (nicht Original-PL/0): `!"String"` und `if … then … else …`.

Erweiterungen des Beleg-Compilers (nur in `language/` verwendet):
`repeat … until`, `true`/`false`, `not`/`and`/`or`, Bedingungen als Ausgabewert,
mehrere Werte in einer `!`-Anweisung, `array a[n]` und `//`-Kommentare.

* Schlüsselwörter sind case-insensitiv (`Procedure` in `t5.pl0`), im Original auch Bezeichner
  (`!I` in `tx.pl0` gibt die Variable `i` aus).
* Einziger Datentyp ist eine Ganzzahl der Breite der Zielarchitektur (16/32/64 Bit).
* `?a` liest eine Zahl (ohne Prompt), `!x` gibt eine Zahl bzw. einen String jeweils mit
  Zeilenumbruch aus.

## Aufbau einer CL0-Datei

Alle Mehrbyte-Werte sind Little Endian.

| Offset | Größe | Inhalt |
|---|---|---|
| 0 | 2 | Anzahl der Prozeduren (inkl. main) |
| 2 | 2 | Wortbreite in Bytes: `02 00` = 16 Bit, `04 00` = 32 Bit, `08 00` = 64 Bit |
| 4 | … | Prozeduren hintereinander, jede beginnt mit `EntryProc` |
| … | n·Wortbreite | Konstantentabelle, beginnt direkt hinter der **in der Datei letzten** Prozedur |

`EntryProc` (`1A`) hat drei 2-Byte-Argumente: Länge der Prozedur in Bytes (inklusive der 7 Bytes
von `EntryProc`), Prozedurnummer (main = 0) und Größe des Variablenbereichs in Bytes.
Die Reihenfolge der Prozeduren in der Datei ist beliebig. Der Referenz-Compiler schreibt
innere Prozeduren zuerst und main zuletzt.

Beispiel `!5.` (Folie 11): `01 00 04 00 | 1a 0c 00 00 00 00 00 | 06 00 00 | 08 | 17 | 05 00 00 00`

## Befehle

Opcodes sind 1 Byte groß, Argumente jeweils 2 Byte (Short). Sprungweiten und Displacements sind
vorzeichenbehaftet. „Adresse“ meint einen Byte-Offset im Stack der VM.

| Op | code.h | outCl0 | Argumente | Wirkung (r24) |
|---|---|---|---|---|
| 00 | puValVrLocl | PushValVarLocal | displ | push Wert der Variable `displ` der aktuellen Prozedur |
| 01 | puValVrMain | PushValVarMain | displ | push Wert der Main-Variable |
| 02 | puValVrGlob | PushValVarGlobal | displ, proc | push Wert der Variable von Prozedur `proc` (siehe unten) |
| 03 | puAdrVrLocl | PushAdrVarLocal | displ | push Adresse lokale Variable |
| 04 | puAdrVrMain | PushAdrVarMain | displ | push Adresse Main-Variable |
| 05 | puAdrVrGlob | PushAdrVarGlobal | displ, proc | push Adresse Variable von Prozedur `proc` |
| 06 | puConst | PushConst | index | push Konstante `index` der Konstantentabelle |
| 07 | storeVal | StoreVal | – | pop Wert, pop Adresse, speichern |
| 08 | putVal | PutVal | – | pop, Ausgabe `printf("%d\n")` |
| 09 | getVal | GetVal | – | pop Adresse, Zahl von stdin lesen (`scanf("%d")`) und dort speichern |
| 0A | vzMinus | VzMinus | – | Vorzeichenwechsel |
| 0B | odd | Odd | – | `x & 1` |
| 0C–0F | OpAdd/OpSub/OpMult/OpDiv | Add/Sub/Mul/Div | – | `a op b` mit b = oberster Wert; Überlauf im Zweierkomplement, Division schneidet Richtung 0 ab |
| 10–15 | cmpEQ/NE/LT/GT/LE/GE | CmpEqual … | – | Vergleich, Ergebnis 1/0 |
| 16 | call | Call | proc | Aufruf |
| 17 | retProc | ReturnProc | – | Rückkehr; aus main: Programmende |
| 18 | jmp | Jmp | rel | `pc += rel`, relativ zum Befehl **nach** dem Sprung |
| 19 | jnot | JmpNot | rel | pop; springt, wenn der Wert 0 ist (jeder andere Wert gilt als wahr) |
| 1A | entryProc | EntryProc | len, proc, vars | Prozedurkopf, reserviert `vars` Bytes |
| 1B | putStrg | PutString | nullterminierter String | Ausgabe `printf("%s\n")`, Bytes unverändert |
| 1C | pop | Pop | – | obersten Wert verwerfen |
| 1D | swap | Swap | – | Adresse auf dem Stack durch den Wert an dieser Adresse ersetzen |
| 1E | EndOfCode | – | – | Programm sofort beenden |
| 1F | put | Put | – | „Wert und Port vom Stack“, in r24 nicht implementiert |
| 20 | get | Get | – | „Adr und Port vom Stack“, in r24 nicht implementiert |
| 21 | OpAddAddr | AddAddr | – | „64-Bit-Adresse + 32-Bit-Offset“, in r24 nicht implementiert |

Die Variablen-Displacements sind Byte-Offsets: Bei 32 Bit hat die zweite Variable `displ` 4,
bei 16 Bit 2, bei 64 Bit 8.

### Aufruf und Variablenzugriff in r24

* r24 hält pro Prozedurnummer einen Eintrag `iFrame`, der auf den Variablenbereich der
  **zuletzt betretenen** Aktivierung dieser Prozedur zeigt (kein statischer Link).
* `call` pusht `iFrame` des Aufrufers, die Rücksprungadresse und die Nummer des Aufrufers.
  `EntryProc` setzt `iFrame` der gerufenen Prozedur auf den aktuellen Stackpointer und
  reserviert den Variablenbereich.
* `retProc` setzt den Stackpointer auf `iFrame` der aktuellen Prozedur zurück und stellt
  Aufrufernummer, Rücksprungadresse und `iFrame` des **Aufrufers** wieder her. Den Eintrag der
  verlassenen Prozedur stellt r24 nicht zurück. Darin liegt die Abweichung, die
  `language/aktivierung_global` prüft.
* Der Start von main wird als `call` nachgebildet. Die Rücksprungadresse 3 zeigt auf Byte 3
  der Datei, das beim Laden mit `EndOfCode` überschrieben wird.

### Ein- und Ausgabe

* Ausgaben: Zahlen dezimal mit `\n`, Strings unverändert mit `\n`. Eingaben werden nicht
  wiederholt und nicht mit einem Prompt versehen.
* Eingabeformat: eine Zahl pro Zeile (`Zahl\n Zahl\n …`), optional mit `+`/`-`. r24 liest
  zwar mit `scanf("%d")` und akzeptiert damit auch mehrere Zahlen pro Zeile, das wird aber nicht
  verlangt und nicht getestet.
