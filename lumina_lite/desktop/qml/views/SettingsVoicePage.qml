import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../components"

ScrollView {
    id: page
    required property var controller
    property alias ttsControl: tts
    property alias ttsVoiceControl: ttsVoice
    property alias ttsRateField: ttsRate
    property alias ttsPitchField: ttsPitch
    property alias sttControl: stt
    property alias sttDeviceControl: sttDevice
    property alias audioDeviceControl: audioDevice
    property alias sttModelDirField: sttModelDir
    property alias frameDurationControl: frameDuration
    property alias vadAggressivenessField: vadAggressiveness
    property alias speechStartField: speechStart
    property alias speechEndField: speechEnd
    property alias minSpeechFramesField: minSpeechFrames

    function load(snapshot) {
        ttsRate.text = snapshot.providers.tts_rate || ""
        ttsPitch.text = snapshot.providers.tts_pitch || ""
        sttModelDir.text = snapshot.providers.stt_model_dir || ""
        vadAggressiveness.text = String(snapshot.audio.vad_aggressiveness)
        speechStart.text = String(snapshot.audio.speech_start_threshold)
        speechEnd.text = String(snapshot.audio.speech_end_threshold)
        minSpeechFrames.text = String(snapshot.audio.min_speech_frames)
    }

    function patch() {
        return {
            "providers": {
                "tts": tts.currentValue || controller.snapshot.providers.tts,
                "tts_voice": ttsVoice.currentValue || "",
                "tts_rate": ttsRate.text.trim(),
                "tts_pitch": ttsPitch.text.trim(),
                "stt": stt.currentValue || controller.snapshot.providers.stt,
                "stt_device": sttDevice.currentValue || "auto",
                "stt_model_dir": sttModelDir.text.trim()
            },
            "audio": {
                "input_device_id": audioDevice.currentValue || "",
                "frame_duration_ms": parseInt(frameDuration.currentValue),
                "vad_aggressiveness": parseInt(vadAggressiveness.text),
                "speech_start_threshold": parseFloat(speechStart.text),
                "speech_end_threshold": parseFloat(speechEnd.text),
                "min_speech_frames": parseInt(minSpeechFrames.text)
            }
        }
    }

    function validationErrors() {
        const errors = {}
        function validate(fieldName, field, minimum, maximum, integerOnly) {
            const raw = field.text.trim()
            const value = Number(raw)
            if (raw.length === 0 || !isFinite(value)
                    || (integerOnly && Math.floor(value) !== value)
                    || value < minimum || value > maximum) {
                errors[fieldName] = bridge.system.trv(
                    integerOnly
                        ? "settings.validation.integer_range"
                        : "settings.validation.number_range",
                    {"field": field.label, "minimum": String(minimum), "maximum": String(maximum)}
                )
                return null
            }
            return value
        }
        validate("vadAggressiveness", vadAggressiveness,
                 controller.numericMinimum("audio.vad_aggressiveness"),
                 controller.numericMaximum("audio.vad_aggressiveness"), true)
        const startValue = validate("speechStart", speechStart,
                                    controller.numericMinimum("audio.speech_start_threshold"),
                                    controller.numericMaximum("audio.speech_start_threshold"), false)
        const endValue = validate("speechEnd", speechEnd,
                                  controller.numericMinimum("audio.speech_end_threshold"),
                                  controller.numericMaximum("audio.speech_end_threshold"), false)
        validate("minSpeechFrames", minSpeechFrames,
                 controller.numericMinimum("audio.min_speech_frames"),
                 controller.minSpeechFramesMaximum(), true)
        if (startValue !== null && endValue !== null && endValue > startValue)
            errors.speechEnd = bridge.system.tr("settings.validation.speech_order")
        return errors
    }
    clip: true
    Column {
        width: page.width - 44
        spacing: 15
        SectionTitle { width: parent.width; title: bridge.system.tr("settings.voice.title"); subtitle: bridge.system.tr("settings.voice.subtitle") }
        LabeledCombo {
            id: tts
            width: parent.width
            label: bridge.system.tr("settings.tts_provider")
            model: [{"label":bridge.system.tr("common.off"),"value":"none"},{"label":"Edge TTS","value":"edge"},{"label":"Windows SAPI","value":"sapi"}]
            combo.textRole:"label"; combo.valueRole:"value"
            combo.onActivated: voiceSelectionTimer.restart()
        }
        LabeledCombo {
            id: ttsVoice
            objectName: "ttsVoiceCombo"
            width: parent.width
            label: bridge.system.tr("settings.tts_voice")
            model: controller.voiceModel()
            combo.textRole: "label"; combo.valueRole: "value"
            combo.enabled: controller.voiceModel().length > 0
            combo.onActivated: controller.scheduleSave(true)
        }
        Row {
            width: parent.width; spacing: 12
            visible: tts.currentValue === "edge"
            LabeledField {
                id: ttsRate
                width: (parent.width-12)/2
                label: bridge.system.tr("settings.tts_rate")
                field.maximumLength: controller.textMaximum("providers.tts_rate")
                field.onEditingFinished: controller.scheduleSave(false)
            }
            LabeledField {
                id: ttsPitch
                width: (parent.width-12)/2
                label: bridge.system.tr("settings.tts_pitch")
                field.maximumLength: controller.textMaximum("providers.tts_pitch")
                field.onEditingFinished: controller.scheduleSave(false)
            }
        }
        LabeledCombo { id: stt; width: parent.width; label: bridge.system.tr("settings.stt_provider"); model: [{"label":bridge.system.tr("common.off"),"value":"none"},{"label":"SenseVoice","value":"sensevoice"}]; combo.textRole:"label"; combo.valueRole:"value"; combo.onActivated: controller.scheduleSave(true) }
        Surface {
            id: speechModelCard
            width: parent.width
            height: speechModelStatus.active ? 226 : 184
            visible: stt.currentValue === "sensevoice"
            property var speechModelStatus: bridge.speech.status
            surfaceColor: speechModelStatus.ready ? "#1648C9A9" : "#161F2430"

            Column {
                anchors.fill: parent
                anchors.margins: 14
                spacing: 8

                Row {
                    width: parent.width
                    spacing: 10
                    Text {
                        width: parent.width - speechModelPhase.width - 10
                        text: bridge.system.tr("settings.speech_model.title")
                        color: Theme.text
                        font.family: Theme.font
                        font.pixelSize: 14
                        font.weight: Font.DemiBold
                    }
                    Text {
                        id: speechModelPhase
                        text: speechModelCard.speechModelStatus.phaseText || ""
                        color: speechModelCard.speechModelStatus.ready ? Theme.mint : Theme.gold
                        font.family: Theme.font
                        font.pixelSize: 12
                    }
                }
                Text {
                    width: parent.width
                    text: bridge.system.tr("settings.speech_model.description")
                    color: Theme.textMuted
                    font.family: Theme.font
                    font.pixelSize: 12
                    wrapMode: Text.Wrap
                }
                ProgressBar {
                    width: parent.width
                    height: 8
                    visible: speechModelCard.speechModelStatus.active
                    from: 0
                    to: 1
                    value: speechModelCard.speechModelStatus.progress || 0
                    Accessible.name: bridge.system.tr("settings.speech_model.title")
                    Accessible.description: speechModelCard.speechModelStatus.progressText || ""
                }
                Text {
                    visible: speechModelCard.speechModelStatus.active
                    text: speechModelCard.speechModelStatus.progressText || ""
                    color: Theme.textMuted
                    font.family: Theme.monoFont
                    font.pixelSize: 11
                }
                Text {
                    width: parent.width
                    visible: (speechModelCard.speechModelStatus.error || "").length > 0
                    text: speechModelCard.speechModelStatus.error || ""
                    color: Theme.gold
                    font.family: Theme.font
                    font.pixelSize: 11
                    wrapMode: Text.Wrap
                }
                Row {
                    spacing: 10
                    PrimaryButton {
                        visible: speechModelCard.speechModelStatus.canDownload
                        enabled: !bridge.configuration.busy
                        text: speechModelCard.speechModelStatus.resumable
                            ? bridge.system.tr("settings.speech_model.resume")
                            : bridge.system.tr("settings.speech_model.download")
                        onClicked: bridge.speech.prepare()
                    }
                    PrimaryButton {
                        visible: speechModelCard.speechModelStatus.canCancel
                        danger: true
                        text: bridge.system.tr("settings.speech_model.cancel")
                        onClicked: bridge.speech.cancelPreparation()
                    }
                }
            }
        }
        Row {
            width: parent.width; spacing: 12
            LabeledCombo {
                id: sttDevice
                width: (parent.width-12)/2
                label: bridge.system.tr("settings.stt_device")
                model: [{"label":bridge.system.tr("common.auto"),"value":"auto"},{"label":"CPU","value":"cpu"},{"label":"CUDA","value":"cuda"}]
                combo.textRole: "label"; combo.valueRole: "value"
                combo.onActivated: controller.scheduleSave(true)
            }
            LabeledCombo {
                id: audioDevice
                objectName: "audioDeviceCombo"
                width: (parent.width-12)/2
                label: bridge.system.tr("settings.audio_device")
                model: controller.snapshot.audioDevices || []
                combo.textRole: "label"; combo.valueRole: "value"
                combo.onActivated: controller.scheduleSave(true)
            }
        }
        LabeledField {
            id: sttModelDir
            width: parent.width
            label: bridge.system.tr("settings.stt_model_dir")
            field.maximumLength: controller.textMaximum("providers.stt_model_dir")
            field.onEditingFinished: controller.scheduleSave(false)
        }
        Row {
            width: parent.width; spacing: 10
            LabeledCombo {
                id: frameDuration
                width:(parent.width-10)/2
                label: bridge.system.tr("settings.frame_duration")
                model: [{"label":"10 ms","value":10},{"label":"20 ms","value":20},{"label":"30 ms","value":30}]
                combo.textRole: "label"; combo.valueRole: "value"
                combo.onActivated: {
                    const maximum = controller.minSpeechFramesMaximum()
                    const current = parseInt(minSpeechFrames.text)
                    if (isFinite(current) && current > maximum)
                        minSpeechFrames.text = String(maximum)
                    controller.scheduleSave(true)
                }
            }
            LabeledField {
                id: vadAggressiveness
                objectName: "vadAggressivenessField"
                width:(parent.width-10)/2
                label: bridge.system.tr("settings.vad_aggressiveness")
                errorText: controller.validationError("vadAggressiveness")
                field.validator: IntValidator {
                    bottom: controller.numericMinimum("audio.vad_aggressiveness")
                    top: controller.numericMaximum("audio.vad_aggressiveness")
                }
                field.onEditingFinished: controller.scheduleSave(false)
            }
        }
        Row {
            width: parent.width; spacing: 10
            LabeledField {
                id: speechStart
                objectName: "speechStartField"
                width:(parent.width-20)/3
                label: bridge.system.tr("settings.speech_start_threshold")
                errorText: controller.validationError("speechStart")
                field.validator: DoubleValidator {
                    bottom: controller.numericMinimum("audio.speech_start_threshold")
                    top: controller.numericMaximum("audio.speech_start_threshold")
                    decimals: 3
                }
                field.onEditingFinished: controller.scheduleSave(false)
            }
            LabeledField {
                id: speechEnd
                objectName: "speechEndField"
                width:(parent.width-20)/3
                label: bridge.system.tr("settings.speech_end_threshold")
                errorText: controller.validationError("speechEnd")
                field.validator: DoubleValidator {
                    bottom: controller.numericMinimum("audio.speech_end_threshold")
                    top: controller.numericMaximum("audio.speech_end_threshold")
                    decimals: 3
                }
                field.onEditingFinished: controller.scheduleSave(false)
            }
            LabeledField {
                id: minSpeechFrames
                objectName: "minSpeechFramesField"
                width:(parent.width-20)/3
                label: bridge.system.tr("settings.min_speech_frames")
                errorText: controller.validationError("minSpeechFrames")
                field.validator: IntValidator {
                    bottom: controller.numericMinimum("audio.min_speech_frames")
                    top: controller.minSpeechFramesMaximum()
                }
                field.onEditingFinished: controller.scheduleSave(false)
            }
        }
        Item { width: 1; height: 72 }
    }
}
