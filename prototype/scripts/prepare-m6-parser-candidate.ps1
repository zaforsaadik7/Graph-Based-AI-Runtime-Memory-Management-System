param(
    [Parameter(Mandatory)]
    [ValidateSet('tree-sitter-python', 'docling-parse', 'unstructured-pdf', 'docvortex-native-pdf', 'ppocr-v6-small', 'silero-vad-6-2-3', 'whisper-base-cpu')]
    [string]$Candidate,
    [string]$WheelDirectory,
    [string]$ModelDirectory
)

$ErrorActionPreference = 'Stop'
$prototype = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$prototypePython = Join-Path $prototype '.venv\Scripts\python.exe'
$candidateHome = Join-Path $env:LOCALAPPDATA "GraphMemoryRuntime\M6Parser\$Candidate-v1"
$candidateVenv = Join-Path $candidateHome 'venv'
$lockName = if ($Candidate -eq 'tree-sitter-python') { 'tree-sitter' } else { $Candidate }
$requirements = Join-Path $prototype "config\m6-$lockName-windows-x64.txt"
$verify = Join-Path $prototype 'src\memory_service\core\parsing\candidate_deployment.py'

if (!(Test-Path -LiteralPath $prototypePython -PathType Leaf)) {
    throw 'Set up the prototype Python environment first.'
}
$base = & $prototypePython -I -c "import platform,sys; assert platform.machine().upper() in ('AMD64','X86_64') and sys.version_info[:3] == (3,12,16); print(sys._base_executable)"
if ($LASTEXITCODE -ne 0 -or !(Test-Path -LiteralPath $base -PathType Leaf)) {
    throw 'The phase requires the pinned prototype CPython 3.12.16 x64 executable.'
}
if (Test-Path -LiteralPath $candidateVenv) {
    $item = Get-Item -LiteralPath $candidateVenv
    if (!$item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'The candidate environment must be a real local directory.'
    }
    & $prototypePython -I $verify verify $candidateVenv $requirements
    if ($LASTEXITCODE -ne 0) { throw 'Existing candidate environment failed verification.' }
    Write-Output 'Verified the existing candidate. No package changes were needed.'
    return
}

if ($Candidate -eq 'unstructured-pdf' -and !$WheelDirectory) {
    throw 'Supply the verified wheel directory for Unstructured, including its model and local build.'
}
$separateModels = $Candidate -in @('ppocr-v6-small', 'silero-vad-6-2-3', 'whisper-base-cpu')
if ($separateModels -and !$ModelDirectory) {
    throw 'Supply the pinned model directory for this candidate.'
}
if ($ModelDirectory -and !$separateModels) {
    throw 'This candidate does not accept a separate model directory.'
}

$staging = Join-Path $candidateHome ('stage-' + [guid]::NewGuid().ToString('N'))
$stagedPython = Join-Path $staging 'Scripts\python.exe'
$previousCache = $env:UV_CACHE_DIR
try {
    uv --no-config venv --offline --no-project --python $base $staging
    if ($LASTEXITCODE -ne 0) { throw 'Candidate environment creation failed.' }
    $env:UV_CACHE_DIR = Join-Path $candidateHome 'installer-cache'
    $indexOptions = @('--default-index', 'https://pypi.org/simple')
    if ($WheelDirectory) {
        $indexOptions = @('--offline', '--no-index', '--find-links', (Resolve-Path -LiteralPath $WheelDirectory).Path)
    }
    uv --no-config pip install @indexOptions --only-binary :all: `
        --link-mode copy --require-hashes --python $stagedPython -r $requirements
    if ($LASTEXITCODE -ne 0) { throw 'Verified candidate wheel installation failed.' }
    uv --no-config pip check --python $stagedPython
    if ($LASTEXITCODE -ne 0) { throw 'Candidate dependency check failed.' }
    if ($ModelDirectory) {
        & $prototypePython -I $verify stage-models $staging $requirements (Resolve-Path -LiteralPath $ModelDirectory).Path
        if ($LASTEXITCODE -ne 0) { throw 'Pinned model verification failed.' }
    }
    & $prototypePython -I $verify record $staging $requirements
    if ($LASTEXITCODE -ne 0) { throw 'Candidate deployment verification failed.' }
    [IO.Directory]::Move($staging, $candidateVenv)
} finally {
    $env:UV_CACHE_DIR = $previousCache
}
