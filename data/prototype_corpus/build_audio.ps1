Add-Type -AssemblyName System.Speech
$audioDir = Join-Path $PSScriptRoot 'sources\media'
New-Item -ItemType Directory -Path $audioDir -Force | Out-Null
$speaker = New-Object System.Speech.Synthesis.SpeechSynthesizer
$speaker.Rate = 0
$speaker.Volume = 100
$speaker.SetOutputToWaveFile((Join-Path $audioDir 'fieldnote_update.wav'))
$speaker.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::Female, [System.Speech.Synthesis.VoiceAge]::Adult)
$speaker.Speak('Maya: Production moved from Flask to FastAPI on February twenty second. SQLite remained the database.')
$speaker.Dispose()

$speaker = New-Object System.Speech.Synthesis.SpeechSynthesizer
$speaker.Rate = 0
$speaker.Volume = 100
$installed = @($speaker.GetInstalledVoices() | ForEach-Object { $_.VoiceInfo })
$female = $installed | Where-Object { $_.Gender -eq [System.Speech.Synthesis.VoiceGender]::Female } | Select-Object -First 1
$male = $installed | Where-Object { $_.Gender -eq [System.Speech.Synthesis.VoiceGender]::Male } | Select-Object -First 1
if (-not $female -or -not $male -or $female.Name -eq $male.Name) {
    $available = ($installed | ForEach-Object { "$($_.Name) [$($_.Gender)]" }) -join ', '
    $speaker.Dispose()
    throw "Two-speaker fixture not built: two distinct female/male voices are required. Available voices: $available"
}
$speaker.SetOutputToWaveFile((Join-Path $audioDir 'fieldnote_two_speakers.wav'))
$speaker.SelectVoice($female.Name)
$speaker.Speak('Maya: The deployment record says PostgreSQL completed on March third.')
$speaker.SelectVoice($male.Name)
$speaker.Speak('Mira: I heard it was delayed, but I do not have confirmation.')
$speaker.Dispose()
$voiceMetadata = [ordered]@{
    fixture = 'fieldnote_two_speakers.wav'
    first_utterance_voice = $female.Name
    second_utterance_voice = $male.Name
    note = 'Synthetic voice identity does not establish real speaker identity; attribution remains a fixture cue only.'
}
$voiceMetadata | ConvertTo-Json | Set-Content -Path (Join-Path $audioDir 'fieldnote_two_speakers.voice_metadata.json') -Encoding utf8
