import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../components"

OverlayShell {
    id: root
    objectName: "settingsView"
    title: bridge.tr("settings.title")
    subtitle: bridge.tr("settings.subtitle")
    glyph: "\uE713"
    property var snapshot: ({})
    property int tab: 0
    property bool initializing: true
    property bool dirty: false
    signal setupRequested()

    function indexFor(model, value, key) {
        for (let i = 0; i < model.length; ++i) {
            if ((key ? model[i][key] : model[i]) === value) return i
        }
        return 0
    }

    function applySelections() {
        language.currentIndex = indexFor(language.model, snapshot.app.language, "value")
        character.currentIndex = indexFor(snapshot.characters || [], snapshot.companion.characterId, "character_id")
        tts.currentIndex = indexFor(tts.model, snapshot.providers.tts, "value")
        ttsVoice.currentIndex = indexFor(ttsVoice.model, snapshot.providers.tts_voice, "value")
        stt.currentIndex = indexFor(stt.model, snapshot.providers.stt, "value")
        sttDevice.currentIndex = indexFor(sttDevice.model, snapshot.providers.stt_device, "value")
        audioDevice.currentIndex = indexFor(snapshot.audioDevices || [], snapshot.audio.input_device_id, "value")
        frameDuration.currentIndex = indexFor(frameDuration.model, snapshot.audio.frame_duration_ms, "value")
        agentMode.currentIndex = indexFor(agentMode.model, snapshot.agent.mode, "value")
        permission.currentIndex = indexFor(permission.model, snapshot.agent.permission_mode, "value")
    }

    function voiceModel() {
        const voices = snapshot.ttsVoices || {}
        return voices[tts.currentValue || snapshot.providers.tts] || []
    }

    function selectDefaultVoice() {
        const model = voiceModel()
        ttsVoice.currentIndex = model.length > 0 ? 0 : -1
    }

    function selectedCharacterDefaultName() {
        const item = (snapshot.characters || [])[character.currentIndex] || {}
        return item.display_name || ""
    }

    function selectedPermissionOption() {
        const options = (snapshot.agent && snapshot.agent.permission_options) || []
        if (permission.currentIndex >= 0 && permission.currentIndex < options.length)
            return options[permission.currentIndex]
        const value = permission.currentValue || (snapshot.agent && snapshot.agent.permission_mode) || ""
        for (let i = 0; i < options.length; ++i) {
            if (options[i].value === value)
                return options[i]
        }
        return ({})
    }

    function load() {
        initializing = true
        snapshot = bridge.settingsSnapshot()
        background.text = snapshot.desktop.backgroundImage || ""
        alwaysOnTop.checked = !!snapshot.desktop.avatarAlwaysOnTop
        dataDir.text = snapshot.app.dataDir || ""
        memoryPath.text = snapshot.memory.path || ""
        recentLimit.text = String(snapshot.memory.recentTurnLimit || 50)
        userName.text = snapshot.companion.userName || ""
        characterName.text = snapshot.companion.displayName || ""
        systemPrompt.text = snapshot.companion.systemPrompt || ""
        ttsRate.text = snapshot.providers.tts_rate || ""
        ttsPitch.text = snapshot.providers.tts_pitch || ""
        sttModelDir.text = snapshot.providers.stt_model_dir || ""
        vadAggressiveness.text = String(snapshot.audio.vad_aggressiveness || 2)
        speechStart.text = String(snapshot.audio.speech_start_threshold || 0.6)
        speechEnd.text = String(snapshot.audio.speech_end_threshold || 0.3)
        minSpeechFrames.text = String(snapshot.audio.min_speech_frames || 3)
        workspace.text = snapshot.agent.workspace_root || ""
        timeout.text = String(snapshot.agent.command_timeout_seconds || 120)
        Qt.callLater(function() {
            root.applySelections()
            root.initializing = false
        })
    }

    function scheduleSave(immediate) {
        if (initializing)
            return
        dirty = true
        if (immediate) {
            saveTimer.stop()
            persist()
        } else {
            saveTimer.restart()
        }
    }

    function persist() {
        if (initializing || !dirty)
            return true
        const characterItem = (snapshot.characters || [])[character.currentIndex] || {}
        const patch = {
            "app": {"language": language.currentValue || snapshot.app.language},
            "desktop": {
                "background_image": background.text.trim(),
                "avatar_always_on_top": alwaysOnTop.checked
            },
            "companion": {
                "character_id": characterItem.character_id || snapshot.companion.characterId,
                "display_name": characterName.text.trim(),
                "user_name": userName.text.trim(),
                "system_prompt": systemPrompt.text.trim()
            },
            "memory": {
                "path": memoryPath.text.trim(),
                "recent_turn_limit": parseInt(recentLimit.text)
            },
            "providers": {
                "tts": tts.currentValue || snapshot.providers.tts,
                "tts_voice": ttsVoice.currentValue || "",
                "tts_rate": ttsRate.text.trim(),
                "tts_pitch": ttsPitch.text.trim(),
                "stt": stt.currentValue || snapshot.providers.stt,
                "stt_device": sttDevice.currentValue || "auto",
                "stt_model_dir": sttModelDir.text.trim()
            },
            "audio": {
                "input_device_id": audioDevice.currentValue || "",
                "frame_duration_ms": parseInt(frameDuration.currentValue || 30),
                "vad_aggressiveness": parseInt(vadAggressiveness.text),
                "speech_start_threshold": parseFloat(speechStart.text),
                "speech_end_threshold": parseFloat(speechEnd.text),
                "min_speech_frames": parseInt(minSpeechFrames.text)
            },
            "agent": {
                "mode": agentMode.currentValue || snapshot.agent.mode,
                "workspace_root": workspace.text.trim(),
                "command_timeout_seconds": parseFloat(timeout.text),
                "permission_mode": permission.currentValue || snapshot.agent.permission_mode
            }
        }
        if (!bridge.saveSettings(patch))
            return false
        dirty = false
        return true
    }

    Timer { id: saveTimer; interval: 450; repeat: false; onTriggered: root.persist() }
    Component.onCompleted: load()
    Component.onDestruction: root.persist()
    onCloseRequested: root.persist()

    contentItem: [
        Dialog {
            id: clearHistoryDialog
            parent: Overlay.overlay
            anchors.centerIn: parent
            modal: true
            title: bridge.tr("settings.clear_history.confirm_title")
            standardButtons: Dialog.Ok | Dialog.Cancel
            onAccepted: bridge.clearConversationHistory()
            contentItem: Text {
                width: 420
                text: bridge.tr("settings.clear_history.confirm_message")
                color: Theme.text
                font.family: Theme.font
                font.pixelSize: 13
                lineHeight: 1.3
                wrapMode: Text.Wrap
            }
        },
        RowLayout {
            anchors.fill: parent
            anchors.margins: 18
            spacing: 16

            Surface {
                Layout.preferredWidth: 190
                Layout.fillHeight: true
                surfaceColor: "#80111620"
                Column {
                    anchors.fill: parent
                    anchors.margins: 10
                    spacing: 5
                    Repeater {
                        model: [
                            {"label": bridge.tr("settings.tab.general"), "glyph": "\uE80F"},
                            {"label": bridge.tr("settings.tab.character"), "glyph": "\uE77B"},
                            {"label": bridge.tr("settings.tab.voice"), "glyph": "\uE720"},
                            {"label": bridge.tr("settings.tab.agent"), "glyph": "\uE945"}
                        ]
                        Button {
                            width: parent.width
                            height: 46
                            hoverEnabled: true
                            contentItem: Row {
                                leftPadding: 10
                                spacing: 10
                                Text { text: modelData.glyph; color: index === root.tab ? Theme.accent : Theme.textMuted; font.family: Theme.iconFont; font.pixelSize: 15; anchors.verticalCenter: parent.verticalCenter }
                                Text { text: modelData.label; color: index === root.tab ? Theme.text : Theme.textMuted; font.family: Theme.font; font.pixelSize: 13; font.weight: index === root.tab ? Font.DemiBold : Font.Normal; anchors.verticalCenter: parent.verticalCenter }
                            }
                            background: Rectangle { radius: 12; color: index === root.tab ? "#20E8799A" : (parent.hovered ? "#10FFFFFF" : "transparent"); border.width: index === root.tab ? 1 : 0; border.color: "#35E8799A" }
                            onClicked: root.tab = index
                        }
                    }
                }
            }

            Surface {
                Layout.fillWidth: true
                Layout.fillHeight: true
                surfaceColor: "#65111620"

                StackLayout {
                    id: pages
                    anchors.fill: parent
                    anchors.margins: 20
                    currentIndex: root.tab

                    ScrollView {
                        clip: true
                        Column {
                            width: pages.width - 44
                            spacing: 16
                            SectionTitle { width: parent.width; title: bridge.tr("settings.general.title"); subtitle: bridge.tr("settings.general.subtitle") }
                            Surface {
                                width: parent.width
                                height: recoveryText.implicitHeight + 34
                                visible: !!(root.snapshot.recovery && root.snapshot.recovery.visible)
                                surfaceColor: "#22E9B96E"
                                border.color: "#52E9B96E"
                                Text {
                                    id: recoveryText
                                    x: 16; y: 16; width: parent.width - 32
                                    text: root.snapshot.recovery ? root.snapshot.recovery.text : ""
                                    color: Theme.warning
                                    font.family: Theme.font
                                    font.pixelSize: 11
                                    wrapMode: Text.Wrap
                                }
                            }
                            LabeledCombo {
                                id: language; width: parent.width
                                label: bridge.tr("common.language")
                                model: [{"label": bridge.tr("common.chinese"), "value": "zh-CN"}, {"label": bridge.tr("common.english"), "value": "en-US"}]
                                combo.textRole: "label"; combo.valueRole: "value"
                                combo.onActivated: root.scheduleSave(true)
                            }
                            LabeledField { id: dataDir; width: parent.width; label: bridge.tr("settings.data_dir"); readOnly: true }
                            Row {
                                width: parent.width
                                spacing: 10
                                LabeledField {
                                    id: background
                                    width: parent.width - backgroundButtons.width - 10
                                    label: bridge.tr("settings.background_image")
                                    readOnly: true
                                    placeholderText: bridge.tr("settings.default_background")
                                }
                                Row {
                                    id: backgroundButtons
                                    anchors.bottom: parent.bottom
                                    spacing: 8
                                    PrimaryButton {
                                        objectName: "chooseBackgroundButton"
                                        text: bridge.tr("settings.choose_background")
                                        subtle: true
                                        onClicked: {
                                            const selected = bridge.chooseBackgroundImage(background.text)
                                            if (selected) {
                                                background.text = selected
                                                root.scheduleSave(true)
                                            }
                                        }
                                    }
                                    PrimaryButton {
                                        objectName: "restoreBackgroundButton"
                                        text: bridge.tr("settings.restore_background")
                                        subtle: true
                                        enabled: background.text.length > 0
                                        onClicked: {
                                            background.text = ""
                                            root.scheduleSave(true)
                                        }
                                    }
                                }
                            }
                            Row {
                                width: parent.width; spacing: 12
                                FormLabel { text: bridge.tr("settings.avatar_always_on_top"); anchors.verticalCenter: parent.verticalCenter }
                                Toggle { id: alwaysOnTop; onToggled: root.scheduleSave(true) }
                            }
                            LabeledField { id: memoryPath; width: parent.width; label: bridge.tr("settings.memory_path"); field.onEditingFinished: root.scheduleSave(false) }
                            LabeledField {
                                id: recentLimit
                                width: parent.width
                                label: bridge.tr("settings.recent_turn_limit")
                                field.validator: IntValidator { bottom: 1; top: 10000 }
                                field.onEditingFinished: root.scheduleSave(false)
                            }
                            Surface {
                                width: parent.width
                                height: logRow.implicitHeight + 30
                                Row {
                                    id: logRow
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.verticalCenter: parent.verticalCenter
                                    anchors.margins: 15
                                    spacing: 16
                                    Column {
                                        width: parent.width - openLogButton.width - 16
                                        spacing: 5
                                        Text { text: bridge.tr("settings.logs"); color: Theme.text; font.family: Theme.font; font.pixelSize: 13; font.weight: Font.DemiBold }
                                        Text { width: parent.width; text: (root.snapshot.diagnostics || {}).logPath || ""; color: Theme.textMuted; font.family: Theme.font; font.pixelSize: 11; elide: Text.ElideMiddle }
                                        Text { width: parent.width; text: bridge.tr("settings.logs.detail"); color: Theme.textMuted; font.family: Theme.font; font.pixelSize: 11; wrapMode: Text.Wrap }
                                    }
                                    PrimaryButton {
                                        id: openLogButton
                                        text: bridge.tr("settings.logs.open")
                                        subtle: true
                                        anchors.verticalCenter: parent.verticalCenter
                                        onClicked: bridge.openLogFolder()
                                    }
                                }
                            }
                            SectionTitle {
                                width: parent.width
                                title: bridge.tr("settings.danger_zone")
                                subtitle: bridge.tr("settings.danger_zone.detail")
                            }
                            Surface {
                                width: parent.width
                                height: clearHistoryRow.implicitHeight + 30
                                surfaceColor: "#18D9475A"
                                border.color: "#48D9475A"
                                Row {
                                    id: clearHistoryRow
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.verticalCenter: parent.verticalCenter
                                    anchors.margins: 15
                                    spacing: 16
                                    Column {
                                        width: parent.width - clearHistoryButton.width - 16
                                        spacing: 5
                                        Text { text:bridge.tr("settings.clear_history"); color:Theme.text; font.family:Theme.font; font.pixelSize:13; font.weight:Font.DemiBold }
                                        Text { width:parent.width; text:bridge.tr("settings.clear_history.detail"); color:Theme.textMuted; font.family:Theme.font; font.pixelSize:11; wrapMode:Text.Wrap }
                                    }
                                    PrimaryButton {
                                        id: clearHistoryButton
                                        objectName: "clearHistoryButton"
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: bridge.tr("settings.clear_history")
                                        danger: true
                                        enabled: !bridge.turnRunning
                                        onClicked: clearHistoryDialog.open()
                                    }
                                }
                            }
                            Item { width: 1; height: 72 }
                        }
                    }

                    ScrollView {
                        clip: true
                        Column {
                            width: pages.width - 44
                            spacing: 16
                            SectionTitle { width: parent.width; title: bridge.tr("settings.character.title"); subtitle: bridge.tr("settings.character.subtitle") }
                            LabeledCombo { id: character; width: parent.width; label: bridge.tr("settings.character"); model: root.snapshot.characters || []; combo.textRole: "display_name"; combo.onActivated: root.scheduleSave(true) }
                            LabeledField {
                                id: characterName
                                objectName: "characterNameField"
                                width: parent.width
                                label: bridge.tr("settings.character_name")
                                placeholderText: root.selectedCharacterDefaultName()
                                field.onEditingFinished: root.scheduleSave(false)
                            }
                            LabeledField { id: userName; width: parent.width; label: bridge.tr("settings.user_name"); field.onEditingFinished: root.scheduleSave(false) }
                            FormLabel { text: bridge.tr("settings.system_prompt") }
                            TextArea {
                                id: systemPrompt; width: parent.width; height: 210
                                color: Theme.text; placeholderTextColor: Theme.textFaint; wrapMode: TextArea.Wrap
                                font.family: Theme.font; font.pixelSize: 13; padding: 14
                                background: Rectangle { radius: 14; color: "#0CFFFFFF"; border.width: 1; border.color: systemPrompt.activeFocus ? Theme.accent : Theme.border }
                                onActiveFocusChanged: if (!activeFocus) root.scheduleSave(false)
                            }
                            Item { width: 1; height: 72 }
                        }
                    }

                    ScrollView {
                        clip: true
                        Column {
                            width: pages.width - 44
                            spacing: 15
                            SectionTitle { width: parent.width; title: bridge.tr("settings.voice.title"); subtitle: bridge.tr("settings.voice.subtitle") }
                            LabeledCombo {
                                id: tts
                                width: parent.width
                                label: bridge.tr("settings.tts_provider")
                                model: [{"label":"关闭","value":"none"},{"label":"Edge TTS","value":"edge"},{"label":"Windows SAPI","value":"sapi"}]
                                combo.textRole:"label"; combo.valueRole:"value"
                                combo.onActivated: {
                                    Qt.callLater(function() {
                                        root.selectDefaultVoice()
                                        root.scheduleSave(true)
                                    })
                                }
                            }
                            LabeledCombo {
                                id: ttsVoice
                                objectName: "ttsVoiceCombo"
                                width: parent.width
                                label: bridge.tr("settings.tts_voice")
                                model: root.voiceModel()
                                combo.textRole: "label"; combo.valueRole: "value"
                                combo.enabled: root.voiceModel().length > 0
                                combo.onActivated: root.scheduleSave(true)
                            }
                            Row {
                                width: parent.width; spacing: 12
                                visible: tts.currentValue === "edge"
                                LabeledField { id: ttsRate; width: (parent.width-12)/2; label: bridge.tr("settings.tts_rate"); field.onEditingFinished: root.scheduleSave(false) }
                                LabeledField { id: ttsPitch; width: (parent.width-12)/2; label: bridge.tr("settings.tts_pitch"); field.onEditingFinished: root.scheduleSave(false) }
                            }
                            LabeledCombo { id: stt; width: parent.width; label: bridge.tr("settings.stt_provider"); model: [{"label":"关闭","value":"none"},{"label":"SenseVoice","value":"sensevoice"}]; combo.textRole:"label"; combo.valueRole:"value"; combo.onActivated: root.scheduleSave(true) }
                            Row {
                                width: parent.width; spacing: 12
                                LabeledCombo {
                                    id: sttDevice
                                    width: (parent.width-12)/2
                                    label: bridge.tr("settings.stt_device")
                                    model: [{"label":"自动","value":"auto"},{"label":"CPU","value":"cpu"},{"label":"CUDA","value":"cuda"}]
                                    combo.textRole: "label"; combo.valueRole: "value"
                                    combo.onActivated: root.scheduleSave(true)
                                }
                                LabeledCombo {
                                    id: audioDevice
                                    objectName: "audioDeviceCombo"
                                    width: (parent.width-12)/2
                                    label: bridge.tr("settings.audio_device")
                                    model: root.snapshot.audioDevices || []
                                    combo.textRole: "label"; combo.valueRole: "value"
                                    combo.onActivated: root.scheduleSave(true)
                                }
                            }
                            LabeledField { id: sttModelDir; width: parent.width; label: bridge.tr("settings.stt_model_dir"); field.onEditingFinished: root.scheduleSave(false) }
                            Row {
                                width: parent.width; spacing: 10
                                LabeledCombo {
                                    id: frameDuration
                                    width:(parent.width-10)/2
                                    label: bridge.tr("settings.frame_duration")
                                    model: [{"label":"10 ms","value":10},{"label":"20 ms","value":20},{"label":"30 ms","value":30}]
                                    combo.textRole: "label"; combo.valueRole: "value"
                                    combo.onActivated: root.scheduleSave(true)
                                }
                                LabeledField {
                                    id: vadAggressiveness
                                    width:(parent.width-10)/2
                                    label: bridge.tr("settings.vad_aggressiveness")
                                    field.validator: IntValidator { bottom: 0; top: 3 }
                                    field.onEditingFinished: root.scheduleSave(false)
                                }
                            }
                            Row {
                                width: parent.width; spacing: 10
                                LabeledField {
                                    id: speechStart
                                    width:(parent.width-20)/3
                                    label: bridge.tr("settings.speech_start_threshold")
                                    field.validator: DoubleValidator { bottom:0.1; top:1.0; decimals:3 }
                                    field.onEditingFinished: root.scheduleSave(false)
                                }
                                LabeledField {
                                    id: speechEnd
                                    width:(parent.width-20)/3
                                    label: bridge.tr("settings.speech_end_threshold")
                                    field.validator: DoubleValidator { bottom:0.068; top:1.0; decimals:3 }
                                    field.onEditingFinished: root.scheduleSave(false)
                                }
                                LabeledField {
                                    id: minSpeechFrames
                                    width:(parent.width-20)/3
                                    label: bridge.tr("settings.min_speech_frames")
                                    field.validator: IntValidator { bottom:5; top:1000 }
                                    field.onEditingFinished: root.scheduleSave(false)
                                }
                            }
                            Item { width: 1; height: 72 }
                        }
                    }

                    ScrollView {
                        clip: true
                        Column {
                            width: pages.width - 44
                            spacing: 16
                            SectionTitle { width: parent.width; title: bridge.tr("settings.agent.title"); subtitle: bridge.tr("settings.agent.subtitle") }
                            LabeledCombo { id: agentMode; width: parent.width; label: bridge.tr("settings.agent_mode"); model: [{"label":bridge.tr("main.mode.chat"),"value":"chat"},{"label":bridge.tr("main.mode.agent"),"value":"agent"}]; combo.textRole:"label"; combo.valueRole:"value"; combo.onActivated: root.scheduleSave(true) }
                            LabeledField { id: workspace; width: parent.width; label: bridge.tr("settings.agent_workspace"); field.onEditingFinished: root.scheduleSave(false) }
                            LabeledField { id: timeout; width: parent.width; label: bridge.tr("settings.agent_timeout"); field.onEditingFinished: root.scheduleSave(false) }
                            LabeledCombo {
                                id: permission; objectName: "agentPermissionField"; width: parent.width; label: bridge.tr("settings.agent_permission")
                                model: snapshot.agent.permission_options || []
                                combo.textRole:"label"; combo.valueRole:"value"
                                combo.onActivated: root.scheduleSave(true)
                            }
                            Surface {
                                id: permissionExplanation
                                objectName: "agentPermissionExplanation"
                                width: parent.width
                                height: permissionExplanationContent.implicitHeight + 30
                                surfaceColor: Theme.panelSoft
                                Column {
                                    id: permissionExplanationContent
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.verticalCenter: parent.verticalCenter
                                    anchors.margins: 15
                                    spacing: 7
                                    Row {
                                        width: parent.width
                                        spacing: 8
                                        Text {
                                            text: "\uE72E"
                                            color: Theme.gold
                                            font.family: Theme.iconFont
                                            font.pixelSize: 16
                                        }
                                        Text {
                                            text: bridge.tr("settings.permission_effective_for", {"cli": snapshot.agent.cli_name || snapshot.agent.cli_id || "Agent CLI"})
                                            color: Theme.text
                                            font.family: Theme.font
                                            font.pixelSize: 13
                                            font.weight: Font.DemiBold
                                        }
                                    }
                                    Text {
                                        objectName: "agentPermissionDetail"
                                        width: parent.width
                                        text: root.selectedPermissionOption().detail || bridge.tr("settings.permission_detail_missing")
                                        color: Theme.textMuted
                                        font.family: Theme.font
                                        font.pixelSize: 12
                                        lineHeight: 1.25
                                        wrapMode: Text.Wrap
                                    }
                                    Text {
                                        width: parent.width
                                        text: bridge.tr("settings.permission_workspace_rule")
                                        color: Theme.gold
                                        font.family: Theme.font
                                        font.pixelSize: 11
                                        lineHeight: 1.2
                                        wrapMode: Text.Wrap
                                    }
                                }
                            }
                            Item { width: 1; height: 72 }
                        }
                    }
                }

                Row {
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    anchors.margins: 18
                    spacing: 10
                    PrimaryButton { text: bridge.tr("settings.run_diagnostics"); subtle: true; onClicked: { root.persist(); root.setupRequested() } }
                    PrimaryButton { text: bridge.tr("common.close"); subtle: true; onClicked: root.closeRequested() }
                }
            }
        }
    ]
}
