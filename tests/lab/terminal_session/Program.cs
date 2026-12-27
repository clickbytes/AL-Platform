using System.Diagnostics;
using System.Text.Json;
using AL.Session.Client;
using AL.Session.Contracts;

if (args is not ["event", var eventFile] ||
    !Guid.TryParse(Environment.GetEnvironmentVariable("AL_SESSION_INSTANCE"), out var instance) ||
    instance == Guid.Empty || !Path.IsPathFullyQualified(eventFile))
    return 2;

using var limit = new CancellationTokenSource(TimeSpan.FromSeconds(90));
var ct = limit.Token;

await using var owner = await SessionClient.OpenAsync(ct);
Require((await owner.ListAsync(ct)).Length == 0, "test owner is not empty");
var session = await owner.CreateInFolderAsync("cmd", 90, 24, AppContext.BaseDirectory, null, ct);
Require(session.CanWrite && !session.Exited, "creator cannot control the synthetic shell");
using var shell = Process.GetProcessById(session.ProcessId);
Require(shell.StartTime.ToUniversalTime().Ticks == session.StartedUtcTicks, "shell birth mismatch");
using var host = VerifiedHost(owner);

var original = new SavedEvent(Guid.NewGuid(), instance, owner.Generation, owner.OwnerProcessId,
    owner.OwnerStartedUtcTicks, session.Id, session.ProcessId, session.StartedUtcTicks);
using (var output = new FileStream(eventFile, FileMode.CreateNew, FileAccess.Write))
    await JsonSerializer.SerializeAsync(output, original, cancellationToken: ct);
var saved = JsonSerializer.Deserialize<SavedEvent>(await File.ReadAllTextAsync(eventFile, ct));
Require(saved == original, "persisted event changed");

await using var viewer = await SessionClient.OpenAsync(ct);
Require(await OpenObservation(saved!, instance, viewer) is { CanWrite: false }, "event did not open an observer");
Require(await OpenObservation(saved! with { SessionId = Guid.NewGuid() }, instance, viewer) is null,
    "event unexpectedly matched another session");
Require(await OpenObservation(saved! with { ShellBirth = original.ShellBirth + 1 }, instance, viewer) is null,
    "event unexpectedly matched a reused process identity");
await owner.WriteAsync(session.Id, session.Epoch, "echo AL-PROBE-BEFORE\r", ct);
await ObserveMarker(viewer, session.Id, "AL-PROBE-BEFORE");
await viewer.DetachAsync(session.Id, ct);
await Denied(() => viewer.ReadAsync(session.Id, -1, ct), SessionErrorCodes.NotAttached);
Require(await OpenObservation(saved!, instance, viewer) is { CanWrite: false }, "event did not reattach");
await ObserveMarker(viewer, session.Id, "AL-PROBE-BEFORE");

var grant = await viewer.TakeAsync(session.Id, session.Epoch, ct);
Require(grant.CanWrite && grant.Epoch > session.Epoch && grant.ProcessId == session.ProcessId,
    "writer transfer did not retain the shell");
await Denied(() => owner.WriteAsync(session.Id, session.Epoch, "echo AL-REVOKED\r", ct),
    SessionErrorCodes.StaleEpoch);
await viewer.WriteAsync(session.Id, grant.Epoch, "echo AL-PROBE-AFTER\r", ct);
var observed = await ObserveMarker(owner, session.Id, "AL-PROBE-AFTER");
Require(!observed.Contains("AL-REVOKED"), "revoked writer changed the shell output");
Console.WriteLine("PASS stored event, exact observer, detach/reattach and writer transfer");

// Only the process authenticated by this private test install, and still at its recorded birth.
host.Kill();
await host.WaitForExitAsync(ct);
await shell.WaitForExitAsync(ct);
await using var fresh = await SessionClient.OpenAsync(ct);
Require(fresh.Generation != original.Generation, "host restart kept the old generation");
Require((await fresh.ListAsync(ct)).Length == 0, "new generation unexpectedly has sessions");
Require(await OpenObservation(saved!, instance, fresh) is null, "stale event matched a new generation");
await Denied(() => fresh.AttachAsync(original.SessionId, ct), SessionErrorCodes.SessionMissing);
var replacement = await fresh.CreateInFolderAsync("cmd", 90, 24, AppContext.BaseDirectory, null, ct);
Require(replacement.Id != original.SessionId, "new shell reused the old session ID");
await fresh.CloseAsync(replacement.Id, replacement.Epoch, ct);
Console.WriteLine("PASS dedicated host restart, old shell exit, stale event and session rejected");
return 0;

async Task<SessionInfo?> OpenObservation(SavedEvent current, Guid lab, SessionClient client)
{
    if (current.Instance != lab || current.Generation != client.Generation ||
        current.OwnerPid != client.OwnerProcessId || current.OwnerBirth != client.OwnerStartedUtcTicks)
        return null;
    var listed = (await client.ListAsync(ct)).SingleOrDefault(item => item.Id == current.SessionId);
    if (!current.Matches(listed))
        return null;
    var attached = await client.AttachAsync(current.SessionId, ct);
    return current.Matches(attached) ? attached : null;
}

async Task<HashSet<string>> ObserveMarker(SessionClient client, Guid id, string expected)
{
    using var deadline = CancellationTokenSource.CreateLinkedTokenSource(ct);
    deadline.CancelAfter(TimeSpan.FromSeconds(10));
    while (true)
    {
        var view = await client.ReadAsync(id, -1, deadline.Token);
        var lines = view.Frame!.Runs.GroupBy(run => run.Row).Select(row =>
            string.Concat(row.OrderBy(run => run.Column).Select(run => run.Text)).Trim()).ToHashSet();
        if (lines.Contains(expected)) return lines;
        await Task.Delay(25, deadline.Token);
    }
}

static Process VerifiedHost(SessionClient client)
{
    var process = Process.GetProcessById(client.OwnerProcessId);
    try
    {
        _ = process.SafeHandle;
        var expected = Path.Combine(AppContext.BaseDirectory, "AL.SessionHost.exe");
        Require(string.Equals(process.MainModule?.FileName, expected, StringComparison.OrdinalIgnoreCase) &&
            process.StartTime.ToUniversalTime().Ticks == client.OwnerStartedUtcTicks,
            "connected process is not the private trial host");
        return process;
    }
    catch
    {
        process.Dispose();
        throw;
    }
}

static async Task Denied(Func<Task> action, string reason)
{
    try { await action(); }
    catch (SessionProtocolException failure) when (failure.Code == reason) { return; }
    throw new InvalidOperationException("request was not denied as expected: " + reason);
}

static void Require(bool condition, string message)
{
    if (!condition) throw new InvalidOperationException(message);
}

internal sealed record SavedEvent(Guid EventId, Guid Instance, Guid Generation, int OwnerPid, long OwnerBirth,
    Guid SessionId, int ShellPid, long ShellBirth)
{
    internal bool Matches(SessionInfo? item) =>
        item is { Exited: false } && item.Id == SessionId && item.ProcessId == ShellPid && item.StartedUtcTicks == ShellBirth;
}
