import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../components"

OverlayShell {
    id: root
    objectName: "settingsView"
    title: I18n.tr("settings.title")
    subtitle: I18n.tr("settings.subtitle")
    statusText: bridge.configuration.deferred
                ? I18n.tr("settings.changes_deferred.status") : ""
    glyph: "\uE713"
    property var snapshot: ({})
    property alias language: generalPage.languageControl
    property alias dataDir: generalPage.dataDirField
    property alias background: generalPage.backgroundField
    property alias alwaysOnTop: generalPage.alwaysOnTopToggle
    property alias memoryPath: generalPage.memoryPathField
    property alias recentLimit: generalPage.recentLimitField
    property alias avatar: characterPage.avatarControl
    property alias characterName: characterPage.characterNameField
    property alias userName: characterPage.userNameField
    property alias systemPrompt: characterPage.systemPromptField
    property alias assertiveness: characterPage.assertivenessSlider
    property alias warmth: characterPage.warmthSlider
    property alias playfulness: characterPage.playfulnessSlider
    property alias candor: characterPage.candorSlider
    property alias initiative: characterPage.initiativeSlider
    property alias tts: voicePage.ttsControl
    property alias ttsVoice: voicePage.ttsVoiceControl
    property alias ttsRate: voicePage.ttsRateField
    property alias ttsPitch: voicePage.ttsPitchField
    property alias stt: voicePage.sttControl
    property alias sttDevice: voicePage.sttDeviceControl
    property alias audioDevice: voicePage.audioDeviceControl
    property alias sttModelDir: voicePage.sttModelDirField
    property alias frameDuration: voicePage.frameDurationControl
    property alias vadAggressiveness: voicePage.vadAggressivenessField
    property alias speechStart: voicePage.speechStartField
    property alias speechEnd: voicePage.speechEndField
    property alias minSpeechFrames: voicePage.minSpeechFramesField
    property alias agentMode: agentPage.agentModeControl
    property alias workspace: agentPage.workspaceField
    property alias timeout: agentPage.timeoutField
    property alias permission: agentPage.permissionControl
    property int tab: 0
    property bool initializing: true
    property bool dirty: bridge.settings.draftDirty
    property bool savePending: bridge.settings.draftSavePending
    property bool refreshPending: false
    property var validationErrors: ({})
    signal setupRequested()

    Connections {
        target: bridge.settings
        function onOptionsChanged() {
            if (root.visible && !root.dirty && !root.savePending
                    && !bridge.configuration.busy && !root.ownsActiveFocus())
                root.load()
            else
                root.refreshPending = true
        }
        function onSettingsSaveFailed(message) {
            root.refreshPending = true
        }
        function onSettingsSaved(path) { }
        function onRoleTendencyOperationFinished(action, tendencyId, ok, message) {
            if (!ok)
                return
            if (!root.dirty && !root.savePending)
                reloadTimer.restart()
            else
                root.refreshPending = true
        }
    }

    Connections {
        target: bridge.configuration
        function onChanged() {
            if (!root.savePending && root.refreshPending && !root.dirty && !root.ownsActiveFocus()) {
                root.refreshPending = false
                root.load()
            }
        }
    }

    function ownsActiveFocus() {
        let item = root.Window.window ? root.Window.window.activeFocusItem : null
        while (item) {
            if (item === root)
                return true
            item = item.parent
        }
        return false
    }

    function indexFor(model, value, key) {
        for (let i = 0; i < model.length; ++i) {
            if ((key ? model[i][key] : model[i]) === value) return i
        }
        return 0
    }

    function applySelections() {
        language.currentIndex = indexFor(language.model, snapshot.app.language, "value")
        avatar.currentIndex = indexFor(snapshot.avatars || [], snapshot.companion.avatarId, "avatar_id")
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

    function selectedAvatarDefaultName() {
        const item = (snapshot.avatars || [])[avatar.currentIndex] || {}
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

    function manualTendencies() {
        return ((root.snapshot.roleState || {}).tendencies || []).filter(
            function(item) {
                return item.source === "manual" && item.status === "active"
            }
        )
    }

    function learnedTendencies() {
        return ((root.snapshot.roleState || {}).tendencies || []).filter(
            function(item) {
                return item.source === "curator" && item.status === "active"
            }
        )
    }

    function setupAttentionText() {
        const status = snapshot.setupStatus || {}
        const missing = status.missing_checks || []
        const lines = []
        for (let index = 0; index < missing.length; ++index)
            lines.push(I18n.tr("settings.setup_attention.missing_" + missing[index]))
        return lines.join("\n")
    }

    function saveRoleAxes() {
        bridge.settings.saveRoleAxes(characterPage.roleAxes())
    }

    function validationError(fieldName) {
        return validationErrors[fieldName] || ""
    }

    function textMaximum(fieldName) {
        const boundaries = snapshot.boundaries || {}
        const text = boundaries.text || {}
        const boundary = text[fieldName] || {}
        return boundary.maxCharacters === undefined
               ? 0 : Number(boundary.maxCharacters)
    }

    function numericMinimum(fieldName) {
        const boundaries = snapshot.boundaries || {}
        const numeric = boundaries.numeric || {}
        const boundary = numeric[fieldName] || {}
        return boundary.minimum === undefined ? 0 : Number(boundary.minimum)
    }

    function numericMaximum(fieldName) {
        const boundaries = snapshot.boundaries || {}
        const numeric = boundaries.numeric || {}
        const boundary = numeric[fieldName] || {}
        return boundary.maximum === undefined ? 0 : Number(boundary.maximum)
    }

    function minSpeechFramesMaximum() {
        const boundaries = snapshot.boundaries || {}
        const byDuration = boundaries.minSpeechFramesByDuration || {}
        const rawDuration = frameDuration.currentValue
                            || (snapshot.audio || {}).frame_duration_ms
        if (rawDuration === undefined || rawDuration === null)
            return root.numericMaximum("audio.min_speech_frames")
        const duration = String(Number(rawDuration))
        return byDuration[duration] === undefined
               ? root.numericMaximum("audio.min_speech_frames")
               : Number(byDuration[duration])
    }

    function validateNumericFields() {
        const errors = Object.assign(
            {},
            generalPage.validationErrors(),
            voicePage.validationErrors(),
            agentPage.validationErrors()
        )
        validationErrors = errors
        return Object.keys(errors).length === 0
    }

    function load() {
        initializing = true
        validationErrors = ({})
        snapshot = bridge.settings.settingsSnapshot()
        generalPage.load(snapshot)
        characterPage.load(snapshot)
        voicePage.load(snapshot)
        agentPage.load(snapshot)
        applySelectionsTimer.restart()
    }

    function scheduleSave(immediate) {
        if (initializing)
            return
        if (!validateNumericFields())
            return
        bridge.settings.stageSettings(settingsPatch(), immediate)
    }

    function settingsPatch() {
        return Object.assign(
            {},
            generalPage.patch(),
            characterPage.patch(),
            voicePage.patch(),
            agentPage.patch()
        )
    }

    function persist() {
        if (initializing || !validateNumericFields())
            return !initializing
        if (dirty)
            bridge.settings.stageSettings(settingsPatch(), true)
        return bridge.settings.flushPendingDraft()
    }

    Timer { id: reloadTimer; interval: 0; repeat: false; onTriggered: root.load() }
    Timer {
        id: applySelectionsTimer
        interval: 0
        repeat: false
        onTriggered: {
            root.applySelections()
            root.initializing = false
        }
    }
    Timer {
        id: voiceSelectionTimer
        interval: 0
        repeat: false
        onTriggered: {
            root.selectDefaultVoice()
            root.scheduleSave(true)
        }
    }
    Component.onCompleted: {
        load()
        bridge.speech.refreshStatus()
    }
    onCloseRequested: bridge.settings.flushPendingDraft()

    contentItem: [
        Dialog {
            id: clearHistoryDialog
            parent: Overlay.overlay
            anchors.centerIn: parent
            width: 460
            modal: true
            title: I18n.tr("settings.clear_history.confirm_title")
            standardButtons: Dialog.Ok | Dialog.Cancel
            onAccepted: bridge.conversation.clearConversationHistory()
            contentItem: Text {
                width: 420
                text: I18n.tr("settings.clear_history.confirm_message")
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
                            {"label": I18n.tr("settings.tab.general"), "glyph": "\uE80F"},
                            {"label": I18n.tr("settings.tab.character"), "glyph": "\uE77B"},
                            {"label": I18n.tr("settings.tab.voice"), "glyph": "\uE720"},
                            {"label": I18n.tr("settings.tab.agent"), "glyph": "\uE945"}
                        ]
                        Button {
                            id: settingsTabButton
                            width: parent.width
                            height: 46
                            hoverEnabled: true
                            text: modelData.label
                            Accessible.name: text
                            Accessible.role: Accessible.PageTab
                            Accessible.selected: index === root.tab
                            contentItem: Row {
                                leftPadding: 10
                                spacing: 10
                                Text { text: modelData.glyph; color: index === root.tab ? Theme.accent : Theme.textMuted; font.family: Theme.iconFont; font.pixelSize: 15; anchors.verticalCenter: parent.verticalCenter }
                                Text { text: modelData.label; color: index === root.tab ? Theme.text : Theme.textMuted; font.family: Theme.font; font.pixelSize: 13; font.weight: index === root.tab ? Font.DemiBold : Font.Normal; anchors.verticalCenter: parent.verticalCenter }
                            }
                            background: Rectangle { radius: 12; color: index === root.tab ? "#20E8799A" : (settingsTabButton.hovered ? "#10FFFFFF" : "transparent"); border.width: index === root.tab ? 1 : 0; border.color: "#35E8799A" }
                            onClicked: root.tab = index
                        }
                    }
                }
            }

            Surface {
                Layout.fillWidth: true
                Layout.fillHeight: true
                surfaceColor: "#65111620"

                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 20
                    spacing: 12

                    StackLayout {
                        id: pages
                        objectName: "settingsPages"
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        currentIndex: root.tab

                        SettingsGeneralPage {
                            id: generalPage
                            controller: root
                            onClearHistoryRequested: clearHistoryDialog.open()
                        }

                        SettingsCharacterPage { id: characterPage; controller: root }

                        SettingsVoicePage { id: voicePage; controller: root }

                        SettingsAgentPage { id: agentPage; controller: root }
                    }

                    RowLayout {
                        objectName: "settingsFooter"
                        Layout.fillWidth: true
                        spacing: 10
                        Item { Layout.fillWidth: true }
                        PrimaryButton { text: I18n.tr("settings.run_diagnostics"); subtle: true; onClicked: { root.persist(); root.setupRequested() } }
                        PrimaryButton { text: I18n.tr("common.close"); subtle: true; onClicked: root.requestClose() }
                    }
                }
            }
        }
    ]
}
