#requires -Version 5.1

# Removes secrets and query strings before anything is written to the log.
function Protect-LogText {
  param([string]$Text, [string]$Secret)
  if ([string]::IsNullOrEmpty($Text)) { return '' }
  $clean = $Text
  if ($clean.Length -gt $script:ExcerptScanChars) {
    $clean = $clean.Substring(0, $script:ExcerptScanChars)
  }
  if (-not [string]::IsNullOrEmpty($Secret)) {
    $clean = $clean.Replace($Secret, '***')
  }
  $clean = [regex]::Replace($clean, '(?i)bearer\s+\S+', 'Bearer ***')
  $clean = [regex]::Replace($clean, '(?i)authorization\s*[:=]\s*\S+', 'Authorization ***')
  $clean = [regex]::Replace($clean, '(https?://[^\s?''"]+)\?[^\s''"]*', '$1')
  $clean = [regex]::Replace($clean, '\s+', ' ').Trim()
  if ($clean.Length -gt $script:LogExcerptChars) {
    return $clean.Substring(0, $script:LogExcerptChars)
  }
  return $clean
}

function Add-WakeLog {
  param([string]$Path, [string]$Secret, [string]$Line)
  $safe = Protect-LogText -Text $Line -Secret $Secret
  $stamp = [DateTimeOffset]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
  $dir = Split-Path -Parent $Path
  if (-not (Test-Path -LiteralPath $dir)) {
    New-Item -ItemType Directory -Path $dir | Out-Null
  }
  $text = $stamp + ' ' + $safe + [Environment]::NewLine
  $utf8 = New-Object System.Text.UTF8Encoding $false
  [System.IO.File]::AppendAllText($Path, $text, $utf8)
}

function Write-WakeLine {
  param([string]$Line)
  [Console]::Out.WriteLine($Line)
}

# Posts JSON bytes. Redirects stay off so the Bearer token is not forwarded.
# Returns Status and Body. Throws only when there is no HTTP response at all.
function Send-WebhookRequest {
  param([string]$Url, [string]$Token, [byte[]]$BodyBytes)
  Enable-Tls12
  $request = [System.Net.HttpWebRequest]::Create($Url)
  $request.Method = 'POST'
  $request.ContentType = 'application/json'
  $request.AllowAutoRedirect = $false
  $request.KeepAlive = $false
  $request.Timeout = $script:HttpTimeoutMs
  $request.ReadWriteTimeout = $script:HttpTimeoutMs
  $request.Headers.Add('Authorization', ('Bearer ' + $Token))
  $request.ContentLength = $BodyBytes.Length
  $request.ServicePoint.Expect100Continue = $false
  $stream = $request.GetRequestStream()
  try {
    $stream.Write($BodyBytes, 0, $BodyBytes.Length)
  } finally {
    $stream.Close()
  }
  $response = Get-WebhookHttpResponse -Request $request
  try {
    return Read-WebhookResponse -Response $response
  } finally {
    $response.Close()
  }
}

function Enable-Tls12 {
  try {
    $tls12 = [Net.SecurityProtocolType]::Tls12
    $current = [Net.ServicePointManager]::SecurityProtocol
    [Net.ServicePointManager]::SecurityProtocol = $current -bor $tls12
  } catch {
    # Windows 10 already negotiates TLS 1.2 when this flag cannot be combined.
    return
  }
}

function Get-WebhookHttpResponse {
  param($Request)
  try {
    return $Request.GetResponse()
  } catch [System.Net.WebException] {
    if ($_.Exception.Response) { return $_.Exception.Response }
    throw
  }
}

function Read-WebhookResponse {
  param($Response)
  $status = [int]$Response.StatusCode
  $stream = $Response.GetResponseStream()
  $reader = New-Object System.IO.StreamReader($stream, [System.Text.Encoding]::UTF8)
  try {
    $text = $reader.ReadToEnd()
  } finally {
    $reader.Close()
  }
  return @{ Status = $status; Body = $text }
}

# Tries once, then at most one more time. Non-200 and transport errors both retry.
function Invoke-WebhookAttempts {
  param(
    [string]$Url,
    [string]$Token,
    [string]$Json,
    [scriptblock]$Send,
    [string]$LogPath,
    [scriptblock]$Pause
  )
  $bytes = [System.Text.Encoding]::UTF8.GetBytes($Json)
  $attempt = 0
  $status = 0
  while ($attempt -lt $script:WebhookMaxAttempts) {
    $attempt++
    try {
      $response = & $Send $Url $Token $bytes
      $status = [int]$response.Status
      if ($status -eq 200) {
        return @{ Ok = $true; Status = 200; Attempts = $attempt }
      }
      $excerpt = [string]$response.Body
      Add-WakeLog -Path $LogPath -Secret $Token -Line ("POST $status summary=$excerpt")
    } catch {
      $status = 0
      $excerpt = $_.Exception.Message
      Add-WakeLog -Path $LogPath -Secret $Token -Line ("POST error summary=$excerpt")
    }
    if ($attempt -lt $script:WebhookMaxAttempts) { & $Pause }
  }
  return @{ Ok = $false; Status = $status; Attempts = $attempt }
}

function Complete-WakePost {
  param($Config, [string]$Json, [scriptblock]$Send, [scriptblock]$Pause)
  if (-not $Send) {
    $Send = {
      param($Url, $Token, $BodyBytes)
      Send-WebhookRequest -Url $Url -Token $Token -BodyBytes $BodyBytes
    }
  }
  if (-not $Pause) {
    $Pause = { Start-Sleep -Seconds $script:RetryPauseSeconds }
  }
  $result = Invoke-WebhookAttempts -Url $Config.PostTo -Token $Config.BearerToken `
    -Json $Json -Send $Send -LogPath $Config.LogPath -Pause $Pause
  if ($result.Ok) {
    Add-WakeLog -Path $Config.LogPath -Secret $Config.BearerToken -Line 'POST 200'
    Write-WakeLine -Line 'webhook accepted 200'
    return 0
  }
  $failed = 'POST failed status=' + $result.Status + ' attempts=' + $result.Attempts
  Add-WakeLog -Path $Config.LogPath -Secret $Config.BearerToken -Line $failed
  Write-WakeLine -Line ('webhook failed status=' + $result.Status)
  return 1
}
