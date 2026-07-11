// FleetService — the synthetic patch target for the TALOS fleet demo (TALOS_BUILD §4.2).
//
// .NET 8 Worker Service + Kestrel, published self-contained single-file.
// Runs as a Windows service (sc.exe create FleetService binPath=...) via
// AddWindowsService(), and runs identically as a console app for local testing.
//
// Build-time knobs (see fleetservice/build-all.ps1):
//   -p:Version=X.Y.Z        -> assembly informational version; surfaces in
//                              /health, /version and the heartbeat text.
//   -p:RegressionAfterS=N   -> baked into assembly metadata. Nonzero = after N
//                              seconds of uptime the service retains ~10MB/s
//                              and /health flips to 500 {"status":"degraded"}.
//
// Endpoints (Kestrel, http://0.0.0.0:8080):
//   GET /health  -> 200 {"status":"ok","version":"<ver>","uptime_s":<n>}
//                   500 {"status":"degraded","version":"<ver>","uptime_s":<n>} once regressed
//   GET /version -> plain-text version

using System.Diagnostics;
using System.Reflection;

var builder = WebApplication.CreateBuilder(new WebApplicationOptions
{
    Args = args,
    // Windows services start in System32; a single-file exe must anchor itself.
    ContentRootPath = AppContext.BaseDirectory,
});

builder.WebHost.UseUrls("http://0.0.0.0:8080");

// Windows-service lifetime when launched by the SCM; no-op when run in a console.
builder.Services.AddWindowsService(options => options.ServiceName = "FleetService");

builder.Services.AddSingleton<ServiceState>();
builder.Services.AddHostedService<HeartbeatWorker>();
builder.Services.AddHostedService<RegressionWorker>();

var app = builder.Build();
var state = app.Services.GetRequiredService<ServiceState>();

app.MapGet("/health", () => state.Degraded
    ? Results.Json(
        new { status = "degraded", version = state.Version, uptime_s = state.UptimeSeconds },
        statusCode: StatusCodes.Status500InternalServerError)
    : Results.Json(
        new { status = "ok", version = state.Version, uptime_s = state.UptimeSeconds }));

app.MapGet("/version", () => Results.Text(state.Version, "text/plain"));

app.Run();


/// <summary>Shared runtime state: version, uptime, regression switch, degraded flag.</summary>
sealed class ServiceState
{
    private readonly Stopwatch _uptime = Stopwatch.StartNew();
    private volatile bool _degraded;

    public string Version { get; } = ReadVersion();
    public int RegressionAfterS { get; } = ReadRegressionAfterS();
    public long UptimeSeconds => (long)_uptime.Elapsed.TotalSeconds;

    public bool Degraded
    {
        get => _degraded;
        set => _degraded = value;
    }

    /// <summary>Informational version from the build (-p:Version=X.Y.Z), +commit suffix stripped.</summary>
    private static string ReadVersion()
    {
        var info = Assembly.GetEntryAssembly()
            ?.GetCustomAttribute<AssemblyInformationalVersionAttribute>()
            ?.InformationalVersion ?? "0.0.0";
        var plus = info.IndexOf('+');
        return plus >= 0 ? info[..plus] : info;
    }

    /// <summary>Seeded-regression delay baked at build time (-p:RegressionAfterS=N); 0 = healthy forever.</summary>
    private static int ReadRegressionAfterS()
    {
        var value = Assembly.GetEntryAssembly()
            ?.GetCustomAttributes<AssemblyMetadataAttribute>()
            .FirstOrDefault(a => a.Key == "RegressionAfterS")?.Value;
        return int.TryParse(value, out var n) && n > 0 ? n : 0;
    }
}

/// <summary>
/// Writes "FleetService v&lt;ver&gt; heartbeat" (Information) to the Windows Application
/// event log, source "FleetService", every 30s. The source is pre-created on lab VMs by
/// provisioning; without it (local console run, no admin) the write fails SOFT — the
/// heartbeat falls back to console logging and the service never crashes.
/// </summary>
sealed class HeartbeatWorker(ServiceState state, ILogger<HeartbeatWorker> logger) : BackgroundService
{
    private const string EventSource = "FleetService";
    private static readonly TimeSpan Interval = TimeSpan.FromSeconds(30);

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        logger.LogInformation(
            "FleetService v{Version} started (regression_after_s={RegressionAfterS})",
            state.Version, state.RegressionAfterS);

        while (!stoppingToken.IsCancellationRequested)
        {
            WriteHeartbeat();
            try
            {
                await Task.Delay(Interval, stoppingToken);
            }
            catch (OperationCanceledException)
            {
                // Host shutting down — exit quietly.
            }
        }
    }

    private void WriteHeartbeat()
    {
        var message = $"FleetService v{state.Version} heartbeat";
        try
        {
            if (OperatingSystem.IsWindows())
            {
                using var log = new EventLog("Application") { Source = EventSource };
                log.WriteEntry(message, EventLogEntryType.Information);
            }
            logger.LogInformation("{Message}", message);
        }
        catch (Exception ex)
        {
            // No event source / not admin / log unavailable: never crash over telemetry.
            logger.LogInformation(
                "{Message} (event log write failed soft: {Reason})", message, ex.Message);
        }
    }
}

/// <summary>
/// Seeded regression (TALOS_BUILD §4.2). When RegressionAfterS &gt; 0: after that many
/// seconds of uptime, allocate AND RETAIN ~10MB every second (pages touched so the
/// working set genuinely climbs) and flip /health to 500 degraded. When 0: dormant.
/// </summary>
sealed class RegressionWorker(ServiceState state, ILogger<RegressionWorker> logger) : BackgroundService
{
    // Intentionally rooted for the life of the process — this leak is the point.
    private readonly List<byte[]> _retained = [];
    private const int ChunkBytes = 10 * 1024 * 1024;            // ~10MB per second
    private const long MaxRetainedBytes = 2L * 1024 * 1024 * 1024; // safety cap: don't take the whole VM down

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        if (state.RegressionAfterS <= 0)
        {
            return; // healthy build — dormant forever
        }

        try
        {
            var remaining = TimeSpan.FromSeconds(state.RegressionAfterS) - TimeSpan.FromSeconds(state.UptimeSeconds);
            if (remaining > TimeSpan.Zero)
            {
                await Task.Delay(remaining, stoppingToken);
            }

            state.Degraded = true;
            logger.LogWarning(
                "Seeded regression triggered after {Seconds}s uptime: retaining ~10MB/s, /health now 500 degraded",
                state.RegressionAfterS);

            long total = 0;
            while (!stoppingToken.IsCancellationRequested)
            {
                if (total < MaxRetainedBytes)
                {
                    var chunk = new byte[ChunkBytes];
                    for (var i = 0; i < chunk.Length; i += 4096)
                    {
                        chunk[i] = 1; // touch every page so the working set actually grows
                    }
                    _retained.Add(chunk);
                    total += ChunkBytes;
                }
                await Task.Delay(TimeSpan.FromSeconds(1), stoppingToken);
            }
        }
        catch (OperationCanceledException)
        {
            // Host shutting down — exit quietly.
        }
    }
}
