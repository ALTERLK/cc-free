# cc-free.ps1 - run a SECOND, isolated Claude Code against YOUR OWN endpoint.
#
# Process-scoped only: no setx, no registry, no PATH change, nothing written to ~/.claude or VS Code.
# Fails closed: if the endpoint is missing, unlisted, or an Anthropic/Claude host, it refuses to start.
#
# Usage:  cc-free.bat            -> interactive session in the work folder
#         cc-free.bat -p "task"  -> headless one-shot (extra args go to claude)
# Optional (set by the GUI backend, process-scoped): CC_FREE_PROFILE=<id from profiles.json> selects a model profile;
# CC_FREE_FILE_CHECKPOINTS=1 turns on file checkpoints (see step 4).
$ClaudeArgs = $args    # plain $args (an advanced-function param block would swallow -p as a common-parameter prefix)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path

function Stop-Launcher([string]$msg) { Write-Host ("cc-free: " + $msg) -ForegroundColor Red; exit 2 }

# 1) Drop everything inherited from other Claude sessions / gateways (snapshot names first, then remove).
$keepBash = $env:CLAUDE_CODE_GIT_BASH_PATH            # Git Bash location is a machine fact, not a credential
$names = @([Environment]::GetEnvironmentVariables('Process').Keys | Where-Object { $_ -like 'ANTHROPIC_*' -or $_ -like 'CLAUDE*' -or $_ -like 'DISABLE_*' -or $_ -like 'MAX_THINKING_*' -or $_ -like 'MCP_TIMEOUT*' -or $_ -like 'API_TIMEOUT_*' })
foreach ($n in $names) { [Environment]::SetEnvironmentVariable($n, $null, 'Process') }
if ($keepBash) { $env:CLAUDE_CODE_GIT_BASH_PATH = $keepBash }
$left = @([Environment]::GetEnvironmentVariables('Process').Keys | Where-Object { ($_ -like 'ANTHROPIC_*' -or $_ -like 'CLAUDE*') -and $_ -ne 'CLAUDE_CODE_GIT_BASH_PATH' })
if ($left.Count -gt 0) { Stop-Launcher ("could not clear inherited variables: " + ($left -join ', ')) }

# 2) Read endpoint.env (KEY=VALUE, '#' comments). Values are never printed.
$envFile = Join-Path $root 'endpoint.env'
$envNote = ''
if ($env:CC_FREE_ENV) {          # offline test/mock configs only: must live INSIDE the cc-free folder; an invalid value refuses (never falls back silently)
    $wantEnv = [IO.Path]::GetFullPath($env:CC_FREE_ENV)
    if (-not $wantEnv.StartsWith($root + '\', [StringComparison]::OrdinalIgnoreCase)) { Stop-Launcher ("CC_FREE_ENV must point inside " + $root) }
    $envFile = $wantEnv
    $envNote = ' | env = ' + (Split-Path -Leaf $wantEnv)
}
if (-not (Test-Path -LiteralPath $envFile)) { Stop-Launcher "missing endpoint.env - copy endpoint.env.example to endpoint.env and fill it in" }
$cfg = @{}
foreach ($line in Get-Content -LiteralPath $envFile) {
    $t = $line.Trim()
    if ($t -eq '' -or $t.StartsWith('#')) { continue }
    $i = $t.IndexOf('=')
    if ($i -lt 1) { continue }
    $cfg[$t.Substring(0, $i).Trim()] = $t.Substring($i + 1).Trim().Trim('"').Trim("'")
}
foreach ($k in 'BASE_URL', 'AUTH_TOKEN', 'MODEL', 'ALLOWED_HOSTS') {
    if (-not $cfg[$k]) { Stop-Launcher ("endpoint.env: " + $k + " is empty") }
}

# 3) Fail-closed endpoint check.
$u = $null
if (-not [Uri]::TryCreate($cfg['BASE_URL'], [UriKind]::Absolute, [ref]$u)) { Stop-Launcher "BASE_URL is not a valid absolute URL" }
$h = $u.Host.ToLowerInvariant()
$loopback = ($h -eq '127.0.0.1' -or $h -eq 'localhost' -or $h -eq '[::1]' -or $h -eq '::1')
if ($u.Scheme -ne 'https' -and -not $loopback) { Stop-Launcher "BASE_URL must be https (plain http is allowed only for a local gateway on 127.0.0.1)" }
foreach ($bad in 'anthropic.com', 'claude.ai', 'claude.com') {
    if ($h -eq $bad -or $h.EndsWith('.' + $bad)) { Stop-Launcher ("BASE_URL points at an Anthropic host (" + $h + ") - refusing") }
}
$allowed = @($cfg['ALLOWED_HOSTS'].Split(',') | ForEach-Object { $_.Trim().ToLowerInvariant() } | Where-Object { $_ })
if ($allowed -notcontains $h) { Stop-Launcher ("host '" + $h + "' is not in ALLOWED_HOSTS") }

# 3b) Optional profile = a NAME (never a secret). The engine always talks to the local gateway, which routes by model name.
#     With CC_FREE_PROFILE the model name - and every alias the engine may use for background calls - is the profile id.
$modelName = $cfg['MODEL']
$smallName = $modelName; if ($cfg['SMALL_MODEL']) { $smallName = $cfg['SMALL_MODEL'] }
$profNote = ''
if ($env:CC_FREE_PROFILE) {
    $profileId = $env:CC_FREE_PROFILE
    if ($profileId -notmatch '^[a-z0-9][a-z0-9_-]{0,31}$') { Stop-Launcher "CC_FREE_PROFILE is not a valid profile id" }
    $profFile = Join-Path (Split-Path -Parent $envFile) 'profiles.json'
    if (-not (Test-Path -LiteralPath $profFile)) { Stop-Launcher "CC_FREE_PROFILE is set but profiles.json is missing next to the env file" }
    try { $profDoc = Get-Content -LiteralPath $profFile -Raw -Encoding UTF8 | ConvertFrom-Json } catch { Stop-Launcher "profiles.json is not valid JSON" }
    $known = @(); if ($profDoc.profiles) { $known = @($profDoc.profiles.PSObject.Properties.Name) }
    if ($known -cnotcontains $profileId) { Stop-Launcher ("profile '" + $profileId + "' is not defined in profiles.json") }
    $modelName = $profileId; $smallName = $profileId
    $profNote = ' | profile = ' + $profileId
}

# 4) Process-scoped configuration.
$cfgDir = Join-Path $env:USERPROFILE '.cc-free'
if ($env:CC_FREE_HOME) {         # separate config/history dir for tests; must live INSIDE the cc-free folder, otherwise refuse
    $wantHome = [IO.Path]::GetFullPath($env:CC_FREE_HOME)
    if (-not $wantHome.StartsWith($root + '\', [StringComparison]::OrdinalIgnoreCase)) { Stop-Launcher ("CC_FREE_HOME must point inside " + $root) }
    if (-not (Test-Path -LiteralPath $wantHome)) { New-Item -ItemType Directory -Path $wantHome -Force | Out-Null }
    $cfgDir = $wantHome
}
$env:CLAUDE_CONFIG_DIR = $cfgDir
$env:ANTHROPIC_BASE_URL = $cfg['BASE_URL']
$env:ANTHROPIC_AUTH_TOKEN = $cfg['AUTH_TOKEN']
$env:ANTHROPIC_MODEL = $modelName
$env:ANTHROPIC_DEFAULT_HAIKU_MODEL = $smallName  # background/small-model alias must also exist on YOUR endpoint
$env:ANTHROPIC_DEFAULT_SONNET_MODEL = $modelName
$env:ANTHROPIC_DEFAULT_OPUS_MODEL = $modelName
foreach ($p in 'NO_PROXY', 'no_proxy') {     # never send loopback gateway traffic through a system/HTTP proxy
    $cur = [Environment]::GetEnvironmentVariable($p, 'Process')
    [Environment]::SetEnvironmentVariable($p, $(if ($cur) { $cur + ',127.0.0.1,localhost' } else { '127.0.0.1,localhost' }), 'Process')
}
$env:CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC = '1'
$env:DISABLE_TELEMETRY = '1'
$env:DISABLE_AUTOUPDATER = '1'
# 4b) The egress guard (gateway\egress.py): every https connection the engine opens to the internet goes through
#     the gateway's guard, which refuses Anthropic's hosts and the engine's telemetry and passes everything else untouched.
#     The switches above are the engine's own promise; the guard does not depend on it. No guard -> no engine (fail closed).
$egPort = 0
try {
    $rq = [System.Net.HttpWebRequest]::Create($cfg['BASE_URL'].TrimEnd('/') + '/_egress')
    $rq.Proxy = $null
    $rq.Timeout = 4000
    $rq.Headers.Add('Authorization', 'Bearer ' + $cfg['AUTH_TOKEN'])
    $resp = $rq.GetResponse()
    try { $egPort = [int]((New-Object IO.StreamReader($resp.GetResponseStream())).ReadToEnd() | ConvertFrom-Json).port } finally { $resp.Close() }
} catch { Stop-Launcher "the gateway's egress guard does not answer - start (or restart) the gateway first (gateway\start-gateway.bat)" }
if ($egPort -lt 1 -or $egPort -gt 65535) { Stop-Launcher "the gateway named no egress guard port" }
$env:HTTPS_PROXY = 'http://127.0.0.1:' + $egPort
$env:https_proxy = $env:HTTPS_PROXY
# Optional (set by the GUI backend only): CC_FREE_FILE_CHECKPOINTS=1 turns on the engine's file checkpoints in headless
# mode, so the GUI can put files back as they were at an earlier message. Step 1 cleared every CLAUDE* variable, so the
# switch is re-added here on purpose; the backups go to the cc-free config dir chosen above (never ~/.claude).
if ($env:CC_FREE_FILE_CHECKPOINTS -eq '1') { $env:CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING = 'true' }
# Optional (set by the GUI backend only): CC_FREE_TMPDIR = a folder of cc-free's own for the engine's temporary files
# (background agents' output, start-up probes). Without it they go to %TEMP%\claude, which the user's own Claude uses too.
$tmpWant = $env:CC_FREE_TMPDIR
if ($tmpWant -and [IO.Path]::IsPathRooted($tmpWant) -and (Test-Path -LiteralPath $tmpWant -PathType Container)) { $env:CLAUDE_CODE_TMPDIR = $tmpWant }
# 5) Dedicated workspace so no .claude/ folders appear in real projects.
$work = Join-Path $root 'work'
# Optional: CC_FREE_CWD may point at a folder INSIDE the cc-free folder (used by the trial runner); anything else is ignored.
$want = $env:CC_FREE_CWD
if ($want -and (Test-Path -LiteralPath $want)) {
    $full = (Resolve-Path -LiteralPath $want).Path
    if ($full.StartsWith($root + '\', [StringComparison]::OrdinalIgnoreCase)) { $work = $full }
}
if (-not (Test-Path -LiteralPath $work)) { New-Item -ItemType Directory -Path $work | Out-Null }
Set-Location -LiteralPath $work

# 6) Which engine. engines\active.json names the version in use (one-click upgrades: gui\backend\ccgui\engines.py);
#    CC_FREE_ENGINE picks another INSTALLED version (the upgrade check runs the probes on a new version before switching).
#    Without engines\active.json the original install in app\ is used.
$engDir = Join-Path $root 'app'
$engRoot = Join-Path $root 'engines'
$engWant = $env:CC_FREE_ENGINE
if (-not $engWant) {
    $act = Join-Path $engRoot 'active.json'
    if (Test-Path -LiteralPath $act) {
        try { $engWant = [string]((Get-Content -LiteralPath $act -Raw -Encoding UTF8 | ConvertFrom-Json).active) } catch { Stop-Launcher "engines\active.json is not valid JSON" }
        if (-not $engWant) { Stop-Launcher "engines\active.json names no engine" }
    }
}
if ($engWant) {
    if ($engWant -notmatch '^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,6}$') { Stop-Launcher "the engine version is not valid" }
    $engDir = Join-Path $engRoot $engWant
}
$claudeCmd = Join-Path $engDir 'node_modules\.bin\claude.cmd'
if (-not (Test-Path -LiteralPath $claudeCmd)) { Stop-Launcher ("the engine is not installed: " + $engDir) }

[Console]::Error.WriteLine("cc-free: endpoint host = " + $h + " | model = " + $modelName + " | config = " + $cfgDir + " | engine = " + (Split-Path -Leaf $engDir) + $envNote + $profNote)   # stderr, so -p JSON on stdout stays clean
& $claudeCmd @ClaudeArgs
exit $LASTEXITCODE
