using System;
using System.Runtime.InteropServices;
using System.Text.Json;
using Devolutions.Terminal.Core;

using var input = Console.OpenStandardInput();
using var engine = new TerminalEngine(10, 4, 8);
Span<byte> next = stackalloc byte[1];
int fed = 0;
while (input.Read(next) == 1)
{
    Require(++fed <= 4096, "PTY output exceeded the fixture limit");
    engine.Feed(next);
}

var row = engine.Buffer.GetRow(1);
Require(row[2].Text == "Ż" && row[3].Text == "λ" && row[4].Text == "界",
    "Expected fragmented UTF-8 at the ANSI cursor position");
Require(row[4].DisplayWidth == 2 && row[5].IsWideContinuation,
    "Expected a double-width CJK cell");
Require(row[2].Attributes.Flags.HasFlag(CellFlags.Bold),
    "Expected the ANSI bold attribute");
Require(engine.CursorX == 5 && engine.CursorY == 3,
    "Expected the final ANSI cursor position");

engine.Resize(14, 6);
Require(engine.Columns == 14 && engine.Rows == 6 && engine.Buffer.GetRow(1)[2].Text == "Ż",
    "Expected the new size and retained text");
for (int i = 0; i < 10; i++)
    engine.Feed("\r\nline"u8);
Require(engine.Buffer.HistoryCount > 0, "Expected retained scrolled history");

Console.WriteLine(JsonSerializer.Serialize(new
{
    result = "passed",
    runtime = RuntimeInformation.FrameworkDescription,
    runtime_id = RuntimeInformation.RuntimeIdentifier,
    bytes_fed_one_at_a_time = fed,
    utf8_and_ansi_cells = true,
    wide_cell_and_bold = true,
    cursor_position = true,
    resize_preserved_text = true,
    retained_history_rows = engine.Buffer.HistoryCount,
}));

static void Require(bool observed, string message)
{
    if (!observed)
        throw new InvalidOperationException(message);
}
