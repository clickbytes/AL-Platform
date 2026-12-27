using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using AL.Desktop;
using AL.Terminal;
using Avalonia;
using SkiaSharp;

var startup = Stopwatch.StartNew();
if (args.Length != 1)
    throw new ArgumentException("Expected one PNG output path");

const int columns = 50;
const int rows = 7;
const string unicode = "Zażółć gęślą jaźń — λ";
using var screen = new TerminalScreen(columns, rows);
using var input = Console.OpenStandardInput();
Span<byte> oneByte = stackalloc byte[1];
int fed = 0;
while (input.Read(oneByte) == 1)
{
    Require(++fed <= 4096, "PTY output exceeded the fixture limit");
    screen.Feed(oneByte);
}
var frame = screen.Snapshot(0);
Require(frame.Runs.Any(run => run.Row == 2 && run.Text.Contains(unicode, StringComparison.Ordinal)
    && run.Foreground == 0xE9AD5B && run.Background == 0x2F3A4A),
    "TerminalScreen did not preserve the synthetic Unicode and ANSI colors");
Require(frame.CursorVisible && frame.CursorColumn == 2 && frame.CursorRow == 5,
    "TerminalScreen produced an unexpected cursor");

var theme = TerminalTheme.Carbon;
var metrics = TerminalMetrics.Default;
const string fontFamily = "DejaVu Sans Mono";
using var regular = SKTypeface.FromFamilyName(fontFamily);
using var bold = SKTypeface.FromFamilyName(fontFamily, SKFontStyle.Bold);
Require(regular.FamilyName == fontFamily && bold.FamilyName == fontFamily
    && TerminalPainter.IsMonospaced(regular) && TerminalPainter.IsMonospaced(bold),
    "Expected the selected fixed-width font");
foreach (Rune rune in unicode.EnumerateRunes())
    Require(regular.GetGlyph(rune.Value) != 0, "A Unicode fixture glyph is missing");
var width = (int)Math.Ceiling(metrics.X(columns) + TerminalGrid.Inset);
var height = (int)Math.Ceiling(metrics.Y(rows) + TerminalGrid.Inset);
using var bitmap = new SKBitmap(width, height);
using var canvas = new SKCanvas(bitmap);
TerminalPainter.Paint(canvas, new Rect(0, 0, width, height), frame, 0, null,
    true, CursorShape.Bar, theme, metrics, regular, bold);
canvas.Flush();
var firstFrameMs = startup.Elapsed.TotalMilliseconds;

var pixels = bitmap.Pixels;
Require(bitmap.GetPixel(0, 0) == SKColor.Parse(theme.Background), "Missing Carbon background");
Require(pixels.Count(pixel => pixel == new SKColor(0x2F, 0x3A, 0x4A)) > 40,
    "Missing exact ANSI background pixels");
Require(pixels.Count(pixel => pixel == new SKColor(0xE9, 0xAD, 0x5B)) > 6,
    "Missing exact ANSI foreground pixels");
Require(bitmap.GetPixel((int)metrics.X(frame.CursorColumn), (int)metrics.Y(frame.CursorRow) + 2)
    == SKColor.Parse(theme.Accent), "Missing painted cursor");
using var png = bitmap.Encode(SKEncodedImageFormat.Png, 100);
using (var file = File.Create(args[0]))
    png.SaveTo(file);
using var process = Process.GetCurrentProcess();
Console.WriteLine(JsonSerializer.Serialize(new
{
    result = "passed",
    renderer = "AL.Desktop.TerminalPainter -> SkiaSharp CPU",
    frame_source = "Linux PTY -> AL.Terminal.TerminalScreen -> TerminalFrame",
    runtime = RuntimeInformation.FrameworkDescription,
    runtime_id = RuntimeInformation.RuntimeIdentifier,
    font = regular.FamilyName,
    pty_bytes_fed_one_at_a_time = fed,
    width,
    height,
    png_bytes = png.Size,
    ansi_colors = true,
    unicode_glyphs = true,
    cursor_pixel = true,
    managed_first_frame_ms = Math.Round(firstFrameMs, 2),
    peak_rss_bytes = process.PeakWorkingSet64,
}));

static void Require(bool observed, string message)
{
    if (!observed)
        throw new InvalidOperationException(message);
}
