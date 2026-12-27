using System.Runtime.InteropServices;
using System.Text.Json;
using AL.Desktop;
using AL.Session.Contracts;
using AL.Terminal;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.ApplicationLifetimes;
using Avalonia.Media;
using Avalonia.Rendering.SceneGraph;
using Avalonia.Skia;
using Avalonia.Themes.Fluent;
using Avalonia.Threading;
using SkiaSharp;

using var input = Console.OpenStandardInput();
var fixture = new byte[4097];
var read = input.ReadAtLeast(fixture, fixture.Length, throwOnEndOfStream: false);
if (read is 0 or > 4096)
    throw new InvalidOperationException("Expected bounded PTY output");
using var screen = new TerminalScreen(60, 10);
screen.Feed(fixture.AsSpan(0, read));
LabWindowApp.Screen = screen;
AppBuilder.Configure<LabWindowApp>()
    .UseX11()
    .UseSkia()
    .With(new X11PlatformOptions
    {
        RenderingMode = [X11RenderingMode.Software],
        UseDBusMenu = false,
        UseDBusFilePicker = false,
        EnableSessionManagement = false,
    })
    .StartWithClassicDesktopLifetime([]);

public sealed class LabWindowApp : Application
{
    internal static TerminalScreen Screen { get; set; } = null!;
    private PosixSignalRegistration? _shutdown;

    public override void Initialize() => Styles.Add(new FluentTheme());

    public override void OnFrameworkInitializationCompleted()
    {
        if (ApplicationLifetime is not IClassicDesktopStyleApplicationLifetime desktop)
            throw new InvalidOperationException("Expected the X11 desktop application lifetime");
        var window = new Window
        {
            Title = "AL Linux Guest Terminal Probe",
            Width = 560,
            Height = 220,
            Position = new PixelPoint(24, 24),
            SystemDecorations = SystemDecorations.None,
            Content = new TerminalSurface(Screen),
        };
        desktop.MainWindow = window;
        _shutdown = PosixSignalRegistration.Create(PosixSignal.SIGTERM, context =>
        {
            context.Cancel = true;
            Dispatcher.UIThread.Post(window.Close);
        });
        desktop.Exit += (_, _) => _shutdown.Dispose();
        base.OnFrameworkInitializationCompleted();
    }
}

internal sealed class TerminalSurface : Control
{
    private const string TestText = "Zażółć gęślą jaźń — λ";
    private static readonly TerminalMetrics Metrics = TerminalMetrics.Default;
    private readonly TerminalScreen _screen;

    internal TerminalSurface(TerminalScreen screen)
    {
        _screen = screen;
        SizeChanged += (_, e) =>
        {
            var columns = Math.Max(1, (int)((e.NewSize.Width - TerminalGrid.Inset) / Metrics.CellWidth));
            var rows = Math.Max(1, (int)((e.NewSize.Height - TerminalGrid.Inset) / Metrics.CellHeight));
            _screen.Resize(columns, rows);
            InvalidateVisual();
        };
    }

    public override void Render(DrawingContext context)
    {
        base.Render(context);
        var frame = _screen.Snapshot(0);
        if (!frame.Runs.Any(run => run.Text.Contains(TestText, StringComparison.Ordinal)
                && run.Foreground == 0xE9AD5B && run.Background == 0x2F3A4A))
            throw new InvalidOperationException("Pinned AL TerminalScreen lost the PTY fixture");
        context.Custom(new Draw(new Rect(Bounds.Size), frame));
    }

    private sealed class Draw(Rect bounds, TerminalFrame frame) : ICustomDrawOperation
    {
        public Rect Bounds { get; } = bounds;
        public bool HitTest(Point point) => Bounds.Contains(point);
        public bool Equals(ICustomDrawOperation? other) => ReferenceEquals(this, other);
        public void Dispose() { }

        public void Render(ImmediateDrawingContext context)
        {
            using var lease = (context.TryGetFeature(typeof(ISkiaSharpApiLeaseFeature)) as ISkiaSharpApiLeaseFeature)?.Lease()
                ?? throw new InvalidOperationException("Expected an Avalonia Skia drawing lease");
            const string family = "DejaVu Sans Mono";
            using var regular = SKTypeface.FromFamilyName(family);
            using var bold = SKTypeface.FromFamilyName(family, SKFontStyle.Bold);
            if (regular.FamilyName != family || bold.FamilyName != family || !TerminalPainter.IsMonospaced(regular)
                    || !TerminalPainter.IsMonospaced(bold) || TestText.EnumerateRunes().Any(rune => regular.GetGlyph(rune.Value) == 0))
                throw new InvalidOperationException("Expected the pinned fixture font and glyph coverage");
            TerminalPainter.Paint(lease.SkCanvas, Bounds, frame, 0, null, true, CursorShape.Bar,
                TerminalTheme.Carbon, Metrics, regular, bold);
            Console.WriteLine(JsonSerializer.Serialize(new
            {
                width = Bounds.Width, height = Bounds.Height, frame.Columns, frame.Rows,
                cursorColumn = frame.CursorColumn, cursorRow = frame.CursorRow,
                cursorX = (int)Metrics.X(frame.CursorColumn), cursorY = (int)Metrics.Y(frame.CursorRow) + 2,
                logicalProcessors = Environment.ProcessorCount,
                gcAvailableBytes = GC.GetGCMemoryInfo().TotalAvailableMemoryBytes,
                runtime = RuntimeInformation.FrameworkDescription,
            }));
        }
    }
}
