param(
    [Parameter(Mandatory = $true)][string]$RequestPath,
    [Parameter(Mandatory = $true)][string]$ResponsePath
)

# Windows PowerShell 5.1 / .NET WinRT bridge. No network, package install,
# registry changes, or default-language fallback. Request text is plain text.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
$utf8 = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = $utf8

function Save-Response([object]$Value) {
    $json = ConvertTo-Json -InputObject $Value -Depth 8 -Compress
    [System.IO.File]::WriteAllText($ResponsePath, $json, $utf8)
}

function Await-WinRT([object]$Operation, [Type]$ResultType) {
    $method = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.IsGenericMethodDefinition -and
        $_.GetGenericArguments().Length -eq 1 -and $_.GetParameters().Length -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    } | Select-Object -First 1
    if ($null -eq $method) { throw 'WinRT AsTask is not available in this PowerShell runtime.' }
    $task = $method.MakeGenericMethod($ResultType).Invoke($null, @($Operation))
    $task.Wait()
    return $task.Result
}

$synth = $null
try {
    $RequestPath = [System.IO.Path]::GetFullPath($RequestPath)
    $ResponsePath = [System.IO.Path]::GetFullPath($ResponsePath)
    $jobDir = [System.IO.Path]::GetDirectoryName($RequestPath)
    if (-not [String]::Equals($jobDir, [System.IO.Path]::GetDirectoryName($ResponsePath), [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Request and response must belong to the same job directory.'
    }
    $requestFile = Get-Item -LiteralPath $RequestPath
    if ($requestFile.Length -gt 65536) { throw 'Voice request is too large.' }
    $request = ConvertFrom-Json -InputObject ([System.IO.File]::ReadAllText($RequestPath, $utf8))
    if ($request.mode -notin @('list', 'synthesize')) { throw 'Unknown voice request mode.' }

    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    [Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType = WindowsRuntime] | Out-Null
    [Windows.Media.SpeechSynthesis.SpeechSynthesisStream, Windows.Media.SpeechSynthesis, ContentType = WindowsRuntime] | Out-Null
    [Windows.Storage.Streams.IInputStream, Windows.Storage.Streams, ContentType = WindowsRuntime] | Out-Null

    $voices = @([Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices | Where-Object {
        $_.Language -ieq 'id-ID'
    } | Sort-Object DisplayName, Id)
    $records = @($voices | ForEach-Object {
        @{ id = $_.Id; name = $_.DisplayName; language = $_.Language }
    })
    if ($request.mode -eq 'list') {
        Save-Response @{ ok = $true; engine = 'windows'; voices = $records }
        exit 0
    }
    if ($voices.Count -eq 0) {
        throw 'Suara Indonesia belum terpasang. Buka Pengaturan Windows > Ucapan > Tambahkan suara > Bahasa Indonesia (Andika).'
    }
    $chosen = $voices[0]
    $voiceId = [string]$request.voice_id
    if (-not [String]::IsNullOrWhiteSpace($voiceId)) {
        $matching = @($voices | Where-Object { $_.Id -ceq $voiceId })
        if ($matching.Count -ne 1) { throw 'Suara Indonesia yang dipilih tidak ditemukan. Periksa ulang daftar suara.' }
        $chosen = $matching[0]
    }
    $chunks = @($request.chunks)
    if ($chunks.Count -lt 1 -or $chunks.Count -gt 50) { throw 'Narration requires 1 to 50 phrases.' }
    $totalLength = 0
    foreach ($chunk in $chunks) {
        if ($chunk -isnot [string] -or [String]::IsNullOrWhiteSpace($chunk) -or $chunk.Contains([char]0)) {
            throw 'Narration phrase is invalid.'
        }
        if ($chunk.Length -gt 96) { throw 'Narration phrase is too long.' }
        $totalLength += $chunk.Length
    }
    if ($totalLength -gt 1200) { throw 'Narration text exceeds 1200 characters.' }
    $chunkDir = Join-Path $jobDir 'chunks'
    [System.IO.Directory]::CreateDirectory($chunkDir) | Out-Null
    $synth = New-Object Windows.Media.SpeechSynthesis.SpeechSynthesizer
    $synth.Voice = $chosen
    $completed = @()
    for ($i = 0; $i -lt $chunks.Count; $i++) {
        Write-Output ('Membaca potongan {0}/{1} dengan {2}.' -f ($i + 1), $chunks.Count, $chosen.DisplayName)
        $speech = $null
        $managed = $null
        $file = $null
        try {
            $operation = $synth.SynthesizeTextToStreamAsync([string]$chunks[$i])
            $speech = Await-WinRT $operation ([Windows.Media.SpeechSynthesis.SpeechSynthesisStream])
            $inputStream = $speech.GetInputStreamAt([UInt64]0)
            $managed = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($inputStream)
            $fileName = '{0:D3}.wav' -f $i
            $filePath = Join-Path $chunkDir $fileName
            $file = [System.IO.File]::Open($filePath, [System.IO.FileMode]::CreateNew,
                [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
            $managed.CopyTo($file)
            $file.Flush()
            $completed += @{ file = $fileName }
        } finally {
            if ($null -ne $file) { $file.Dispose() }
            if ($null -ne $managed) { $managed.Dispose() }
            if ($null -ne $speech) { $speech.Dispose() }
        }
    }
    Save-Response @{ ok = $true; engine = 'windows';
        voice = @{ id = $chosen.Id; name = $chosen.DisplayName; language = $chosen.Language };
        chunks = $completed }
    Write-Output 'Narasi Windows selesai.'
    exit 0
} catch {
    $message = $_.Exception.Message
    try { Save-Response @{ ok = $false; error = $message } } catch {}
    [Console]::Error.WriteLine($message)
    exit 1
} finally {
    if ($null -ne $synth) { $synth.Dispose() }
}
