#requires -Version 5.1

$script:DefaultCoalesceSeconds = 60
$script:WebhookMaxAttempts = 2
$script:RetryPauseSeconds = 1
$script:HttpTimeoutMs = 30000
$script:LockWaitMs = 10000
$script:MaxFieldChars = 500
$script:LogExcerptChars = 180
$script:ExcerptScanChars = 2000
$script:PlaceholderToken = 'REPLACE_WITH_YOUR_SECRET'
$script:WebhookSource = 'thunderbird'
$script:DefaultMutexName = 'Local\ElderBrainThunderbirdWebhook'

# Reads the local JSON config.
# Returns Ok plus PostTo, BearerToken, CoalesceSeconds, LogPath, and StatePath.
# Ok is false when the file is missing, JSON is invalid, the URL is not http(s),
# or the token is blank or still the example placeholder. The error text never
# includes the token.
function Read-WebhookConfig {
  param([string]$Path)
  if (-not (Test-Path -LiteralPath $Path)) {
    $message = '找不到配置文件: ' + $Path
    $message += '。请把 config.example.json 复制到该路径，并填写 postTo 和 bearerToken。'
    return @{ Ok = $false; Error = $message }
  }
  try {
    $raw = [System.IO.File]::ReadAllText($Path, [System.Text.Encoding]::UTF8)
    $parsed = $raw | ConvertFrom-Json
  } catch {
    return @{ Ok = $false; Error = '配置文件不是有效的 JSON。' }
  }
  $postTo = ([string]$parsed.postTo).Trim()
  $token = ([string]$parsed.bearerToken).Trim()
  $urlError = Test-WebhookUrl -Url $postTo
  if ($urlError) { return @{ Ok = $false; Error = $urlError } }
  $tokenError = Test-BearerToken -Token $token
  if ($tokenError) { return @{ Ok = $false; Error = $tokenError } }
  $windowResult = Read-CoalesceSeconds -Parsed $parsed
  if (-not $windowResult.Ok) { return @{ Ok = $false; Error = $windowResult.Error } }
  $dir = Split-Path -Parent $Path
  return @{
    Ok = $true
    Error = ''
    PostTo = $postTo
    BearerToken = $token
    CoalesceSeconds = $windowResult.Window
    LogPath = (Join-Path $dir 'wake.log')
    StatePath = (Join-Path $dir 'coalesce-state.json')
  }
}

function Get-DefaultConfigPath {
  $root = [Environment]::GetFolderPath('LocalApplicationData')
  if ([string]::IsNullOrWhiteSpace($root)) { $root = $env:LOCALAPPDATA }
  $elder = Join-Path $root 'ElderBrain'
  $dir = Join-Path $elder 'thunderbird-webhook'
  return (Join-Path $dir 'config.json')
}

function Test-WebhookUrl {
  param([string]$Url)
  $uri = $null
  $absolute = [UriKind]::Absolute
  if (-not [Uri]::TryCreate($Url, $absolute, [ref]$uri)) {
    return 'postTo 必须是完整的 http 或 https 地址。'
  }
  if ($uri.Scheme -ne 'https' -and $uri.Scheme -ne 'http') {
    return 'postTo 只允许 http 或 https。'
  }
  return ''
}

function Test-BearerToken {
  param([string]$Token)
  $blank = [string]::IsNullOrWhiteSpace($Token)
  if ($blank -or $Token -eq $script:PlaceholderToken) {
    return 'bearerToken 仍是占位符或为空。请只在本地配置文件里填写密钥。'
  }
  return ''
}

function Read-CoalesceSeconds {
  param($Parsed)
  $names = @($Parsed.PSObject.Properties.Name)
  if ($names -notcontains 'coalesceSeconds') {
    return @{ Ok = $true; Window = $script:DefaultCoalesceSeconds; Error = '' }
  }
  $windowValue = 0
  $windowText = [string]$Parsed.coalesceSeconds
  $parsedOk = [int]::TryParse($windowText, [ref]$windowValue)
  if (-not $parsedOk -or $windowValue -lt 0) {
    return @{ Ok = $false; Window = 0; Error = 'coalesceSeconds 必须是大于或等于 0 的整数。' }
  }
  return @{ Ok = $true; Window = $windowValue; Error = '' }
}

# Maps FiltaQuilla's comma-separated argv into mail fields.
# Unknown tokens are ignored. A flag without a following value stays empty.
function Get-MailArguments {
  param([string[]]$ArgumentList)
  $result = @{
    Account = ''
    Folder = ''
    From = ''
    Subject = ''
    Force = $false
    ConfigPath = ''
  }
  if (-not $ArgumentList) { return $result }
  $names = @{
    '--account' = 'Account'
    '--folder' = 'Folder'
    '--from' = 'From'
    '--subject' = 'Subject'
    '--config' = 'ConfigPath'
  }
  for ($index = 0; $index -lt $ArgumentList.Count; $index++) {
    $token = [string]$ArgumentList[$index]
    if ($token -eq '--force') {
      $result.Force = $true
      continue
    }
    if (-not $names.ContainsKey($token)) { continue }
    $value = Read-NextArgument -ArgumentList $ArgumentList -Index ([ref]$index)
    $result[$names[$token]] = $value
  }
  return $result
}

function Read-NextArgument {
  param([string[]]$ArgumentList, [ref]$Index)
  $next = $Index.Value + 1
  if ($next -ge $ArgumentList.Count) { return '' }
  $value = [string]$ArgumentList[$next]
  if ($value.StartsWith('--')) { return '' }
  $Index.Value = $next
  return $value
}

# Builds the JSON object. source is always present. Empty mail fields are omitted.
function New-WebhookJson {
  param([string]$Account, [string]$Folder, [string]$From, [string]$Subject)
  $body = @{ source = $script:WebhookSource }
  Add-WebhookField -Body $body -Name 'account' -Value $Account
  Add-WebhookField -Body $body -Name 'folder' -Value $Folder
  Add-WebhookField -Body $body -Name 'from' -Value $From
  Add-WebhookField -Body $body -Name 'subject' -Value $Subject
  return ($body | ConvertTo-Json -Compress)
}

function Add-WebhookField {
  param($Body, [string]$Name, [string]$Value)
  $limited = Limit-Text -Value $Value
  if ([string]::IsNullOrWhiteSpace($limited)) { return }
  $Body[$Name] = $limited
}

function Limit-Text {
  param([string]$Value)
  if ([string]::IsNullOrEmpty($Value)) { return '' }
  if ($Value.Length -le $script:MaxFieldChars) { return $Value }
  return $Value.Substring(0, $script:MaxFieldChars)
}

# Leading-edge window: the first call in a quiet period may POST.
# Later calls before WindowSeconds elapse are one coalesced skip.
function Get-CoalesceDecision {
  param(
    [int]$LastPostUnix,
    [int]$Suppressed,
    [int]$NowUnix,
    [int]$WindowSeconds,
    [bool]$Force
  )
  if ($Force -or $WindowSeconds -le 0) {
    return @{ Post = $true; LastPostUnix = $NowUnix; Suppressed = 0 }
  }
  $elapsed = $NowUnix - $LastPostUnix
  $inside = $LastPostUnix -gt 0 -and $elapsed -lt $WindowSeconds
  if ($inside) {
    return @{
      Post = $false
      LastPostUnix = $LastPostUnix
      Suppressed = $Suppressed + 1
    }
  }
  return @{ Post = $true; LastPostUnix = $NowUnix; Suppressed = 0 }
}

function Read-CoalesceState {
  param([string]$Path)
  $empty = @{ LastPostUnix = 0; Suppressed = 0 }
  if (-not (Test-Path -LiteralPath $Path)) { return $empty }
  try {
    $raw = [System.IO.File]::ReadAllText($Path, [System.Text.Encoding]::UTF8)
    $parsed = $raw | ConvertFrom-Json
    $last = 0
    $suppressed = 0
    if ($parsed.lastPostUnix) { $last = [int]$parsed.lastPostUnix }
    if ($parsed.suppressed) { $suppressed = [int]$parsed.suppressed }
    return @{ LastPostUnix = $last; Suppressed = $suppressed }
  } catch {
    # A broken state file must not block the wake-up.
    return $empty
  }
}

function Write-CoalesceState {
  param([string]$Path, [int]$LastPostUnix, [int]$Suppressed)
  $dir = Split-Path -Parent $Path
  if (-not (Test-Path -LiteralPath $dir)) {
    New-Item -ItemType Directory -Path $dir | Out-Null
  }
  $payload = @{ lastPostUnix = $LastPostUnix; suppressed = $Suppressed }
  $json = $payload | ConvertTo-Json -Compress
  $tempPath = $Path + '.tmp'
  $utf8 = New-Object System.Text.UTF8Encoding $false
  [System.IO.File]::WriteAllText($tempPath, $json, $utf8)
  [System.IO.File]::Copy($tempPath, $Path, $true)
  Remove-Item -LiteralPath $tempPath -Force
}

function Update-CoalesceGate {
  param(
    [string]$StatePath,
    [int]$NowUnix,
    [int]$WindowSeconds,
    [bool]$Force,
    [string]$MutexName
  )
  $lock = Enter-WakeLock -MutexName $MutexName
  try {
    if (-not $lock.Owned) {
      return @{ Post = $true; Suppressed = 0; LockTimedOut = $true }
    }
    $state = Read-CoalesceState -Path $StatePath
    $decision = Get-CoalesceDecision -LastPostUnix $state.LastPostUnix `
      -Suppressed $state.Suppressed -NowUnix $NowUnix `
      -WindowSeconds $WindowSeconds -Force $Force
    Write-CoalesceState -Path $StatePath -LastPostUnix $decision.LastPostUnix `
      -Suppressed $decision.Suppressed
    return @{
      Post = $decision.Post
      Suppressed = $decision.Suppressed
      LockTimedOut = $false
    }
  } finally {
    Exit-WakeLock -Lock $lock
  }
}

function Enter-WakeLock {
  param([string]$MutexName)
  $mutex = New-Object System.Threading.Mutex($false, $MutexName)
  $owned = $false
  try {
    $owned = $mutex.WaitOne($script:LockWaitMs)
  } catch [System.Threading.AbandonedMutexException] {
    $owned = $true
  }
  return @{ Mutex = $mutex; Owned = $owned }
}

function Exit-WakeLock {
  param($Lock)
  if ($Lock.Owned) { $Lock.Mutex.ReleaseMutex() }
  $Lock.Mutex.Dispose()
}

. (Join-Path $PSScriptRoot 'wake-grok-http.ps1')


# Loads config, coalesces bursts, and posts once. Returns a process exit code.
# 0 means the webhook returned 200 or this call was coalesced.
# 1 means the POST failed after its retry. 2 means the local config cannot be used.
function Invoke-WakeGrok {
  param(
    [string[]]$ArgumentList = @(),
    [scriptblock]$Send,
    [scriptblock]$Pause,
    [int]$NowUnix = 0,
    [string]$MutexName = ''
  )
  $parsed = Get-MailArguments -ArgumentList $ArgumentList
  $configPath = $parsed.ConfigPath
  if (-not $configPath) { $configPath = Get-DefaultConfigPath }
  $config = Read-WebhookConfig -Path $configPath
  if (-not $config.Ok) {
    Write-WakeLine -Line $config.Error
    return 2
  }
  if ($NowUnix -le 0) {
    $NowUnix = [int][DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
  }
  if (-not $MutexName) { $MutexName = $script:DefaultMutexName }
  $json = New-WebhookJson -Account $parsed.Account -Folder $parsed.Folder `
    -From $parsed.From -Subject $parsed.Subject
  $gate = Update-CoalesceGate -StatePath $config.StatePath -NowUnix $NowUnix `
    -WindowSeconds $config.CoalesceSeconds -Force $parsed.Force -MutexName $MutexName
  if ($gate.LockTimedOut) {
    Add-WakeLog -Path $config.LogPath -Secret $config.BearerToken `
      -Line 'lock timeout; posting anyway'
  }
  if (-not $gate.Post) {
    $skip = 'coalesced skip suppressed=' + $gate.Suppressed
    Add-WakeLog -Path $config.LogPath -Secret $config.BearerToken -Line $skip
    Write-WakeLine -Line 'coalesced skip'
    return 0
  }
  return (Complete-WakePost -Config $config -Json $json -Send $Send -Pause $Pause)
}
