param(
    [ValidateSet("Start", "Check")]
    [string]$Mode = "Start"
)

$ErrorActionPreference = "Stop"
$script:Candidates = @()

function Add-PythonCandidate {
    param([string]$Executable, [string[]]$PrefixArgs = @())
    if (-not $Executable) { return }
    if (-not (Test-Path -LiteralPath $Executable -PathType Leaf)) { return }
    # Skip the placeholder that opens the Microsoft Store instead of Python.
    if ($Executable -match '[\\/]Microsoft[\\/]WindowsApps[\\/]python(?:3)?\.exe$') { return }
    $alreadyAdded = $script:Candidates | Where-Object {
        $_.Executable -eq $Executable -and ($_.PrefixArgs -join ' ') -eq ($PrefixArgs -join ' ')
    }
    if (-not $alreadyAdded) {
        $script:Candidates += [pscustomobject]@{ Executable = $Executable; PrefixArgs = @($PrefixArgs) }
    }
}

try {
    if ($env:STUDIO_PYTHON) {
        Add-PythonCandidate -Executable ($env:STUDIO_PYTHON.Trim('"'))
    }
    $pyLauncher = Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue
    if ($pyLauncher) { Add-PythonCandidate -Executable $pyLauncher.Source -PrefixArgs @('-3') }
    foreach ($name in @('python.exe', 'python3.exe')) {
        $command = Get-Command $name -CommandType Application -ErrorAction SilentlyContinue
        if ($command) { Add-PythonCandidate -Executable $command.Source }
    }
    foreach ($distribution in @('miniconda3', 'anaconda3', 'miniforge3')) {
        foreach ($environment in @('wangp', 'wan2gp')) {
            Add-PythonCandidate -Executable (Join-Path $env:USERPROFILE "$distribution\envs\$environment\python.exe")
        }
        Add-PythonCandidate -Executable (Join-Path $env:USERPROFILE "$distribution\python.exe")
    }
    foreach ($version in @('314', '313', '312', '311', '310')) {
        Add-PythonCandidate -Executable (Join-Path $env:LOCALAPPDATA "Programs\Python\Python$version\python.exe")
    }

    $selected = $null
    foreach ($candidate in $script:Candidates) {
        $arguments = @($candidate.PrefixArgs) + @('-c', 'import sys; print(int(sys.version_info >= (3, 10)))')
        try {
            $result = & $candidate.Executable @arguments 2>$null
            if ($LASTEXITCODE -eq 0 -and ($result -join "`n").Trim() -eq '1') {
                $selected = $candidate
                break
            }
        } catch {
            # Try the next known interpreter. No installation or environment edits.
        }
    }

    if (-not $selected) {
        Write-Host "Python 3.10 atau lebih baru belum ditemukan."
        Write-Host "Jika WanGP sudah berjalan, Python-nya mungkin berada di folder environment lain."
        Write-Host "Gunakan terminal environment WanGP, lalu jalankan: python studio.py --check"
        Write-Host "Atau tentukan STUDIO_PYTHON ke path lengkap python.exe milikmu."
        Write-Host "Jika Python belum dipasang, sumber resmi: https://www.python.org/downloads/windows/"
        Write-Host "Paket ini tidak memasang atau mengunduh apa pun secara otomatis."
        exit 2
    }

    $entry = Join-Path $PSScriptRoot "studio.py"
    if (-not (Test-Path -LiteralPath $entry -PathType Leaf)) {
        Write-Host "studio.py tidak ditemukan. Ekstrak seluruh isi ZIP terlebih dahulu."
        exit 2
    }
    Write-Host "Studio Video Lokal - Tahap 3"
    Write-Host ("Python: " + $selected.Executable)
    Push-Location $PSScriptRoot
    try {
        $arguments = @($selected.PrefixArgs) + @($entry)
        if ($Mode -eq 'Check') {
            $arguments += '--check'
            Write-Host "Memeriksa alat yang sudah terpasang..."
        } else {
            Write-Host "Membuka studio lokal. Biarkan jendela ini terbuka selama memakai studio."
            Write-Host "Tekan Ctrl+C di jendela ini untuk menghentikan studio."
        }
        & $selected.Executable @arguments
        $resultCode = $LASTEXITCODE
        if ($null -eq $resultCode) { $resultCode = 0 }
    } finally {
        Pop-Location
    }
    exit $resultCode
} catch {
    Write-Host ("Studio belum dapat dibuka: " + $_.Exception.Message)
    Write-Host "Simpan pesan ini agar langkah berikutnya dapat disesuaikan."
    exit 1
}
