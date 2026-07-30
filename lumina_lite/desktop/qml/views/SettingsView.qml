import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../components"

OverlayShell {
    id: root
    objectName: "settingsView"
    title: bridge.system.tr("settings.title")
    subtitle: bridge.system.tr("settings.subtitle")
    statusText: bridge.settings.configMutationDeferred
                ? bridge.system.tr("settings.changes_deferred.status") : ""
    glyph: "\uE713"
    property var snapshot: ({})
    property int tab: 0
    property bool initializing: true
    property bool dirty: false
    property bool savePending: false
    property bool refreshPending: false
    property var validationErrors: ({})
    signal setupRequested()

    Connections {
        target: bridge.settings
        function onOptionsChanged() {
            if (root.visible && !root.dirty && !root.savePending
                    && !bridge.settings.configMutationBusy && !root.ownsActiveFocus())
                root.load()
            else
                root.refreshPending = true
        }
        function onSettingsSaveFailed(message) {
            root.dirty = true
            root.savePending = bridge.settings.configMutationBusy
        }
        function onSettingsSaved(path) {
            root.savePending = bridge.settings.configMutationBusy
        }
        function onConfigMutationChanged() {
            root.savePending = bridge.settings.configMutationBusy
            if (!root.savePending && root.refreshPending && !root.dirty && !root.ownsActiveFocus()) {
                root.refreshPending = false
                root.load()
            }
        }
        function onRoleTendencyOperationFinished(action, tendencyId, ok, message) {
            if (!ok)
                return
            if (!root.dirty && !root.savePending)
                Qt.callLater(root.load)
            else
                root.refreshPending = true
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
            lines.push(bridge.system.tr("settings.setup_attention.missing_" + missing[index]))
        return lines.join("\n")
    }

    function saveRoleAxes() {
        bridge.settings.saveRoleAxes({
            "assertiveness": assertiveness.value,
            "warmth": warmth.value,
            "playfulness": playfulness.value,
            "candor": candor.value,
            "initiative": initiative.value
        })
    }

    function validationError(fieldName) {
        return validationErrors[fieldName] || ""
    }

    function textMaximum(fieldName, fallback) {
        const boundaries = snapshot.boundaries || {}
        const text = boundaries.text || {}
        const boundary = text[fieldName] || {}
        return Number(boundary.maxCharacters || fallback)
    }

    function numericMinimum(fieldName, fallback) {
        const boundaries = snapshot.boundaries || {}
        const numeric = boundaries.numeric || {}
        const boundary = numeric[fieldName] || {}
        return Number(boundary.minimum === undefined ? fallback : boundary.minimum)
    }

    function numericMaximum(fieldName, fallback) {
        const boundaries = snapshot.boundaries || {}
        const numeric = boundaries.numeric || {}
        const boundary = numeric[fieldName] || {}
        return Number(boundary.maximum === undefined ? fallback : boundary.maximum)
    }

    function minSpeechFramesMaximum() {
        const boundaries = snapshot.boundaries || {}
        const byDuration = boundaries.minSpeechFramesByDuration || {}
        const duration = String(
            Number(frameDuration.currentValue
                   || (snapshot.audio || {}).frame_duration_ms
                   || 30)
        )
        return Number(
            byDuration[duration]
            || root.numericMaximum("audio.min_speech_frames", 2000)
        )
    }

    function validateNumericFields() {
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
                    {
                        "field": field.label,
                        "minimum": String(minimum),
                        "maximum": String(maximum)
                    }
                )
                return null
            }
            return value
        }
        validate(
            "recentLimit",
            recentLimit,
            root.numericMinimum("memory.recent_turn_limit", 1),
            root.numericMaximum("memory.recent_turn_limit", 1000),
            true
        )
        validate(
            "vadAggressiveness",
            vadAggressiveness,
            root.numericMinimum("audio.vad_aggressiveness", 0),
            root.numericMaximum("audio.vad_aggressiveness", 3),
            true
        )
        const startValue = validate(
            "speechStart",
            speechStart,
            root.numericMinimum("audio.speech_start_threshold", 0.1),
            root.numericMaximum("audio.speech_start_threshold", 1.0),
            false
        )
        const endValue = validate(
            "speechEnd",
            speechEnd,
            root.numericMinimum("audio.speech_end_threshold", 0.068),
            root.numericMaximum("audio.speech_end_threshold", 1.0),
            false
        )
        validate(
            "minSpeechFrames",
            minSpeechFrames,
            root.numericMinimum("audio.min_speech_frames", 5),
            root.minSpeechFramesMaximum(),
            true
        )
        validate(
            "timeout",
            timeout,
            root.numericMinimum("agent.command_timeout_seconds", 0.001),
            root.numericMaximum("agent.command_timeout_seconds", 86400),
            false
        )
        if (startValue !== null && endValue !== null && endValue > startValue)
            errors.speechEnd = bridge.system.tr("settings.validation.speech_order")
        validationErrors = errors
        return Object.keys(errors).length === 0
    }

    function load() {
        initializing = true
        validationErrors = ({})
        snapshot = bridge.settings.settingsSnapshot()
        background.text = snapshot.desktop.backgroundImage || ""
        alwaysOnTop.checked = !!snapshot.desktop.avatarAlwaysOnTop
        dataDir.text = snapshot.app.dataDir || ""
        memoryPath.text = snapshot.memory.path || ""
        recentLimit.text = String(snapshot.memory.recentTurnLimit || 50)
        userName.text = snapshot.companion.userName || ""
        characterName.text = snapshot.companion.displayName || ""
        systemPrompt.text = snapshot.companion.systemPrompt || ""
        const roleState = snapshot.roleState || {}
        const axes = roleState.character_axes || {}
        assertiveness.value = Number(axes.assertiveness || 0)
        warmth.value = Number(axes.warmth || 0)
        playfulness.value = Number(axes.playfulness || 0)
        candor.value = Number(axes.candor || 0)
        initiative.value = Number(axes.initiative || 0)
        ttsRate.text = snapshot.providers.tts_rate || ""
        ttsPitch.text = snapshot.providers.tts_pitch || ""
        sttModelDir.text = snapshot.providers.stt_model_dir || ""
        vadAggressiveness.text = String(
            snapshot.audio.vad_aggressiveness === undefined
            || snapshot.audio.vad_aggressiveness === null
                ? 2 : snapshot.audio.vad_aggressiveness
        )
        speechStart.text = String(snapshot.audio.speech_start_threshold || 0.6)
        speechEnd.text = String(snapshot.audio.speech_end_threshold || 0.3)
        minSpeechFrames.text = String(snapshot.audio.min_speech_frames || 15)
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
        if (!validateNumericFields()) {
            saveTimer.stop()
            return
        }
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
        if (!validateNumericFields())
            return false
        const avatarItem = (snapshot.avatars || [])[avatar.currentIndex] || {}
        const patch = {
            "app": {"language": language.currentValue || snapshot.app.language},
            "desktop": {
                "background_image": background.text.trim(),
                "avatar_always_on_top": alwaysOnTop.checked
            },
            "companion": {
                "avatar_id": avatarItem.avatar_id || snapshot.companion.avatarId,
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
        if (!bridge.settings.saveSettings(patch))
            return false
        dirty = false
        savePending = true
        return true
    }

    Timer { id: saveTimer; interval: 450; repeat: false; onTriggered: root.persist() }
    Component.onCompleted: {
        load()
        bridge.settings.refreshSpeechModelStatus()
    }
    Component.onDestruction: root.persist()
    onCloseRequested: root.persist()

    contentItem: [
        Dialog {
            id: clearHistoryDialog
            parent: Overlay.overlay
            anchors.centerIn: parent
            width: 460
            modal: true
            title: bridge.system.tr("settings.clear_history.confirm_title")
            standardButtons: Dialog.Ok | Dialog.Cancel
            onAccepted: bridge.conversation.clearConversationHistory()
            contentItem: Text {
                width: 420
                text: bridge.system.tr("settings.clear_history.confirm_message")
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
                            {"label": bridge.system.tr("settings.tab.general"), "glyph": "\uE80F"},
                            {"label": bridge.system.tr("settings.tab.character"), "glyph": "\uE77B"},
                            {"label": bridge.system.tr("settings.tab.voice"), "glyph": "\uE720"},
                            {"label": bridge.system.tr("settings.tab.agent"), "glyph": "\uE945"}
                        ]
                        Button {
                            id: settingsTabButton
                            width: parent.width
                            height: 46
                            hoverEnabled: true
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
                            SectionTitle { width: parent.width; title: bridge.system.tr("settings.general.title"); subtitle: bridge.system.tr("settings.general.subtitle") }
                            Surface {
                                id: setupAttentionCard
                                objectName: "setupAttentionCard"
                                width: parent.width
                                height: setupAttentionColumn.implicitHeight + 32
                                visible: !!root.snapshot.setupStatus
                                         && !root.snapshot.setupStatus.ready
                                surfaceColor: "#22E9B96E"
                                border.color: "#52E9B96E"
                                Column {
                                    id: setupAttentionColumn
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.margins: 16
                                    anchors.verticalCenter: parent.verticalCenter
                                    spacing: 8
                                    Text {
                                        text: bridge.system.tr("settings.setup_attention.title")
                                        color: Theme.warning
                                        font.family: Theme.font
                                        font.pixelSize: 13
                                        font.weight: Font.DemiBold
                                    }
                                    Text {
                                        width: parent.width
                                        text: bridge.system.tr("settings.setup_attention.detail")
                                        color: Theme.textMuted
                                        font.family: Theme.font
                                        font.pixelSize: 11
                                        wrapMode: Text.Wrap
                                    }
                                    Text {
                                        id: setupAttentionDetail
                                        objectName: "setupAttentionDetail"
                                        width: parent.width
                                        text: root.setupAttentionText()
                                        color: Theme.warning
                                        font.family: Theme.font
                                        font.pixelSize: 11
                                        lineHeight: 1.25
                                        wrapMode: Text.Wrap
                                    }
                                    PrimaryButton {
                                        text: bridge.system.tr("settings.run_diagnostics")
                                        subtle: true
                                        onClicked: {
                                            root.persist()
                                            root.setupRequested()
                                        }
                                    }
                                }
                            }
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
                                label: bridge.system.tr("common.language")
                                model: [{"label": bridge.system.tr("common.chinese"), "value": "zh-CN"}, {"label": bridge.system.tr("common.english"), "value": "en-US"}]
                                combo.textRole: "label"; combo.valueRole: "value"
                                combo.onActivated: root.scheduleSave(true)
                            }
                            LabeledField { id: dataDir; width: parent.width; label: bridge.system.tr("settings.data_dir"); readOnly: true }
                            Row {
                                width: parent.width
                                spacing: 10
                                LabeledField {
                                    id: background
                                    width: parent.width - backgroundButtons.width - 10
                                    label: bridge.system.tr("settings.background_image")
                                    readOnly: true
                                    placeholderText: bridge.system.tr("settings.default_background")
                                }
                                Row {
                                    id: backgroundButtons
                                    anchors.bottom: parent.bottom
                                    spacing: 8
                                    PrimaryButton {
                                        objectName: "chooseBackgroundButton"
                                        text: bridge.system.tr("settings.choose_background")
                                        subtle: true
                                        onClicked: {
                                            const selected = bridge.settings.chooseBackgroundImage(background.text)
                                            if (selected) {
                                                background.text = selected
                                                root.scheduleSave(true)
                                            }
                                        }
                                    }
                                    PrimaryButton {
                                        objectName: "restoreBackgroundButton"
                                        text: bridge.system.tr("settings.restore_background")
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
                                FormLabel { text: bridge.system.tr("settings.avatar_always_on_top"); anchors.verticalCenter: parent.verticalCenter }
                                Toggle { id: alwaysOnTop; label:bridge.system.tr("settings.avatar_always_on_top"); onToggled: root.scheduleSave(true) }
                            }
                            LabeledField {
                                id: memoryPath
                                width: parent.width
                                label: bridge.system.tr("settings.memory_path")
                                field.maximumLength: root.textMaximum("memory.path", 4096)
                                field.onEditingFinished: root.scheduleSave(false)
                            }
                            LabeledField {
                                id: recentLimit
                                objectName: "recentLimitField"
                                width: parent.width
                                label: bridge.system.tr("settings.recent_turn_limit")
                                errorText: root.validationError("recentLimit")
                                field.validator: IntValidator {
                                    bottom: root.numericMinimum("memory.recent_turn_limit", 1)
                                    top: root.numericMaximum("memory.recent_turn_limit", 1000)
                                }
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
                                        Text { text: bridge.system.tr("settings.logs"); color: Theme.text; font.family: Theme.font; font.pixelSize: 13; font.weight: Font.DemiBold }
                                        Text { width: parent.width; text: (root.snapshot.diagnostics || {}).logPath || ""; color: Theme.textMuted; font.family: Theme.font; font.pixelSize: 11; elide: Text.ElideMiddle }
                                        Text { width: parent.width; text: bridge.system.tr("settings.logs.detail"); color: Theme.textMuted; font.family: Theme.font; font.pixelSize: 11; wrapMode: Text.Wrap }
                                    }
                                    PrimaryButton {
                                        id: openLogButton
                                        text: bridge.system.tr("settings.logs.open")
                                        subtle: true
                                        anchors.verticalCenter: parent.verticalCenter
                                        onClicked: bridge.system.openLogFolder()
                                    }
                                }
                            }
                            SectionTitle {
                                width: parent.width
                                title: bridge.system.tr("settings.danger_zone")
                                subtitle: bridge.system.tr("settings.danger_zone.detail")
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
                                        width: parent.width - historyActionButtons.width - 16
                                        spacing: 5
                                        Text { text:bridge.system.tr("settings.clear_history"); color:Theme.text; font.family:Theme.font; font.pixelSize:13; font.weight:Font.DemiBold }
                                        Text { width:parent.width; text:bridge.system.tr("settings.clear_history.detail"); color:Theme.textMuted; font.family:Theme.font; font.pixelSize:11; wrapMode:Text.Wrap }
                                    }
                                    Row {
                                        id: historyActionButtons
                                        anchors.verticalCenter: parent.verticalCenter
                                        spacing: 8
                                        PrimaryButton {
                                            text: bridge.system.tr(
                                                "settings.clear_history.open_archive"
                                            )
                                            subtle: true
                                            onClicked: bridge.system.openHistoryArchiveFolder()
                                        }
                                        PrimaryButton {
                                            id: clearHistoryButton
                                            objectName: "clearHistoryButton"
                                            text: bridge.system.tr("settings.clear_history")
                                            danger: true
                                            enabled: !bridge.conversation.turnRunning
                                            onClicked: clearHistoryDialog.open()
                                        }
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
                            SectionTitle { width: parent.width; title: bridge.system.tr("settings.character.title"); subtitle: bridge.system.tr("settings.character.subtitle") }
                            LabeledCombo { id: avatar; width: parent.width; label: bridge.system.tr("settings.character"); model: root.snapshot.avatars || []; combo.textRole: "display_name"; combo.onActivated: root.scheduleSave(true) }
                            LabeledField {
                                id: characterName
                                objectName: "characterNameField"
                                width: parent.width
                                label: bridge.system.tr("settings.character_name")
                                placeholderText: root.selectedAvatarDefaultName()
                                field.maximumLength: root.textMaximum("companion.display_name", 1024)
                                field.onEditingFinished: root.scheduleSave(false)
                            }
                            LabeledField {
                                id: userName
                                width: parent.width
                                label: bridge.system.tr("settings.user_name")
                                field.maximumLength: root.textMaximum("companion.user_name", 1024)
                                field.onEditingFinished: root.scheduleSave(false)
                            }
                            FormLabel { text: bridge.system.tr("settings.system_prompt") }
                            BoundedTextArea {
                                id: systemPrompt; width: parent.width; height: 210
                                color: Theme.text; placeholderTextColor: Theme.textFaint; wrapMode: TextArea.Wrap
                                font.family: Theme.font; font.pixelSize: 13; padding: 14
                                characterLimit: root.textMaximum("companion.system_prompt", 131072)
                                background: Rectangle { radius: 14; color: "#0CFFFFFF"; border.width: 1; border.color: systemPrompt.activeFocus ? Theme.accent : Theme.border }
                                onActiveFocusChanged: if (!activeFocus) root.scheduleSave(false)
                            }
                            Text {
                                width: parent.width
                                horizontalAlignment: Text.AlignRight
                                text: bridge.system.trv(
                                    "settings.character_count",
                                    {
                                        "count": systemPrompt.text.length,
                                        "limit": systemPrompt.characterLimit
                                    }
                                )
                                color: Theme.textFaint
                                font.family: Theme.font
                                font.pixelSize: 11
                            }
                            SectionTitle { width: parent.width; title: bridge.system.tr("settings.personality.title"); subtitle: bridge.system.tr("settings.personality.subtitle") }
                            LabeledSlider { id: assertiveness; width: parent.width; label: bridge.system.tr("settings.personality.assertiveness"); onValueCommitted: root.saveRoleAxes() }
                            LabeledSlider { id: warmth; width: parent.width; label: bridge.system.tr("settings.personality.warmth"); onValueCommitted: root.saveRoleAxes() }
                            LabeledSlider { id: playfulness; width: parent.width; label: bridge.system.tr("settings.personality.playfulness"); onValueCommitted: root.saveRoleAxes() }
                            LabeledSlider { id: candor; width: parent.width; label: bridge.system.tr("settings.personality.candor"); onValueCommitted: root.saveRoleAxes() }
                            LabeledSlider { id: initiative; width: parent.width; label: bridge.system.tr("settings.personality.initiative"); onValueCommitted: root.saveRoleAxes() }
                            FormLabel { text: bridge.system.tr("settings.personality.manual") }
                            Text {
                                width: parent.width
                                visible: root.manualTendencies().length === 0
                                text: bridge.system.tr("settings.personality.manual_empty")
                                color: Theme.textMuted
                                font.family: Theme.font
                                font.pixelSize: 12
                                wrapMode: Text.Wrap
                            }
                            Repeater {
                                model: root.manualTendencies()
                                delegate: Surface {
                                    id: manualTendencyCard
                                    required property var modelData
                                    width: parent.width
                                    height: manualTendencyContent.implicitHeight + 24
                                    surfaceColor: Theme.panelSoft
                                    Column {
                                        id: manualTendencyContent
                                        anchors.left: parent.left
                                        anchors.right: parent.right
                                        anchors.top: parent.top
                                        anchors.margins: 12
                                        spacing: 8
                                        BoundedTextArea {
                                            id: manualTendencyEditor
                                            width: parent.width
                                            height: Math.max(76, contentHeight + 28)
                                            text: modelData.content || ""
                                            color: Theme.text
                                            placeholderTextColor: Theme.textFaint
                                            wrapMode: TextArea.Wrap
                                            font.family: Theme.font
                                            font.pixelSize: 13
                                            padding: 12
                                            characterLimit: root.textMaximum(
                                                "role.tendency_content",
                                                4000
                                            )
                                            enabled: !bridge.settings.roleTendencyBusy
                                            background: Rectangle {
                                                radius: 12
                                                color: "#0CFFFFFF"
                                                border.width: 1
                                                border.color: manualTendencyEditor.activeFocus
                                                              ? Theme.accent
                                                              : Theme.border
                                            }
                                            onActiveFocusChanged: {
                                                const content = text.trim()
                                                if (!activeFocus
                                                        && content.length > 0
                                                        && content !== (modelData.content || ""))
                                                    bridge.settings.saveRoleTendency(
                                                        modelData.id || "",
                                                        content
                                                    )
                                            }
                                        }
                                        Row {
                                            width: parent.width
                                            spacing: 10
                                            Text {
                                                width: parent.width - archiveManualTendency.width - 10
                                                text: bridge.system.trv(
                                                    "settings.character_count",
                                                    {
                                                        "count": manualTendencyEditor.text.length,
                                                        "limit": manualTendencyEditor.characterLimit
                                                    }
                                                )
                                                color: Theme.textFaint
                                                font.family: Theme.font
                                                font.pixelSize: 11
                                            }
                                            PrimaryButton {
                                                id: archiveManualTendency
                                                text: bridge.system.tr(
                                                    "settings.personality.archive"
                                                )
                                                danger: true
                                                enabled: !bridge.settings.roleTendencyBusy
                                                onClicked: bridge.settings.archiveRoleTendency(
                                                    modelData.id || ""
                                                )
                                            }
                                        }
                                    }
                                }
                            }
                            FormLabel {
                                text: bridge.system.tr(
                                    "settings.personality.manual_add"
                                )
                            }
                            BoundedTextArea {
                                id: newManualTendency
                                objectName: "newManualTendencyField"
                                width: parent.width
                                height: 96
                                color: Theme.text
                                placeholderText: bridge.system.tr(
                                    "settings.personality.manual_placeholder"
                                )
                                placeholderTextColor: Theme.textFaint
                                wrapMode: TextArea.Wrap
                                font.family: Theme.font
                                font.pixelSize: 13
                                padding: 14
                                characterLimit: root.textMaximum(
                                    "role.tendency_content",
                                    4000
                                )
                                enabled: !bridge.settings.roleTendencyBusy
                                background: Rectangle {
                                    radius: 14
                                    color: "#0CFFFFFF"
                                    border.width: 1
                                    border.color: newManualTendency.activeFocus
                                                  ? Theme.accent
                                                  : Theme.border
                                }
                            }
                            Row {
                                width: parent.width
                                spacing: 10
                                Text {
                                    width: parent.width - addManualTendency.width - 10
                                    text: bridge.system.trv(
                                        "settings.character_count",
                                        {
                                            "count": newManualTendency.text.length,
                                            "limit": newManualTendency.characterLimit
                                        }
                                    )
                                    color: Theme.textFaint
                                    font.family: Theme.font
                                    font.pixelSize: 11
                                }
                                PrimaryButton {
                                    id: addManualTendency
                                    objectName: "addManualTendencyButton"
                                    text: bridge.system.tr(
                                        "settings.personality.add"
                                    )
                                    enabled: !bridge.settings.roleTendencyBusy
                                             && newManualTendency.text.trim().length > 0
                                    onClicked: bridge.settings.saveRoleTendency(
                                        "",
                                        newManualTendency.text.trim()
                                    )
                                }
                            }
                            FormLabel { text: bridge.system.tr("settings.personality.learned") }
                            Text {
                                width: parent.width
                                visible: root.learnedTendencies().length === 0
                                text: bridge.system.tr(
                                    "settings.personality.learned_empty"
                                )
                                color: Theme.textMuted
                                font.family: Theme.font
                                font.pixelSize: 12
                                wrapMode: Text.Wrap
                            }
                            Repeater {
                                model: root.learnedTendencies()
                                delegate: RowLayout {
                                    required property var modelData
                                    width: parent.width
                                    TextArea {
                                        id: learnedTendency
                                        Layout.fillWidth: true
                                        Layout.preferredHeight: Math.max(
                                            68,
                                            contentHeight + 24
                                        )
                                        text: modelData.content || ""
                                        readOnly: true
                                        selectByMouse: true
                                        wrapMode: TextArea.Wrap
                                        color: Theme.text
                                        font.family: Theme.font
                                        font.pixelSize: 12
                                        padding: 12
                                        hoverEnabled: true
                                        ToolTip.visible: hovered
                                        ToolTip.text: JSON.stringify(modelData.evidence || [])
                                        background: Rectangle {
                                            radius: 12
                                            color: "#0CFFFFFF"
                                            border.width: 1
                                            border.color: Theme.border
                                        }
                                    }
                                    PrimaryButton {
                                        text: bridge.system.tr(
                                            "settings.personality.confirm_manual"
                                        )
                                        subtle: true
                                        enabled: !bridge.settings.roleTendencyBusy
                                        onClicked: bridge.settings.confirmRoleTendency(
                                            modelData.content || ""
                                        )
                                        ToolTip.visible: hovered
                                        ToolTip.text: bridge.system.tr(
                                            "settings.personality.confirm_manual_detail"
                                        )
                                        hoverEnabled: true
                                        }
                                }
                            }
                            PrimaryButton {
                                text: bridge.system.tr("settings.personality.reset")
                                danger: true
                                onClicked: bridge.settings.resetAutomaticRoleGrowth()
                            }
                            Item { width: 1; height: 72 }
                        }
                    }

                    ScrollView {
                        clip: true
                        Column {
                            width: pages.width - 44
                            spacing: 15
                            SectionTitle { width: parent.width; title: bridge.system.tr("settings.voice.title"); subtitle: bridge.system.tr("settings.voice.subtitle") }
                            LabeledCombo {
                                id: tts
                                width: parent.width
                                label: bridge.system.tr("settings.tts_provider")
                                model: [{"label":bridge.system.tr("common.off"),"value":"none"},{"label":"Edge TTS","value":"edge"},{"label":"Windows SAPI","value":"sapi"}]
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
                                label: bridge.system.tr("settings.tts_voice")
                                model: root.voiceModel()
                                combo.textRole: "label"; combo.valueRole: "value"
                                combo.enabled: root.voiceModel().length > 0
                                combo.onActivated: root.scheduleSave(true)
                            }
                            Row {
                                width: parent.width; spacing: 12
                                visible: tts.currentValue === "edge"
                                LabeledField {
                                    id: ttsRate
                                    width: (parent.width-12)/2
                                    label: bridge.system.tr("settings.tts_rate")
                                    field.maximumLength: root.textMaximum("providers.tts_rate", 256)
                                    field.onEditingFinished: root.scheduleSave(false)
                                }
                                LabeledField {
                                    id: ttsPitch
                                    width: (parent.width-12)/2
                                    label: bridge.system.tr("settings.tts_pitch")
                                    field.maximumLength: root.textMaximum("providers.tts_pitch", 256)
                                    field.onEditingFinished: root.scheduleSave(false)
                                }
                            }
                            LabeledCombo { id: stt; width: parent.width; label: bridge.system.tr("settings.stt_provider"); model: [{"label":bridge.system.tr("common.off"),"value":"none"},{"label":"SenseVoice","value":"sensevoice"}]; combo.textRole:"label"; combo.valueRole:"value"; combo.onActivated: root.scheduleSave(true) }
                            Surface {
                                id: speechModelCard
                                width: parent.width
                                height: speechModelStatus.active ? 226 : 184
                                visible: stt.currentValue === "sensevoice"
                                property var speechModelStatus: bridge.settings.speechModelStatus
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
                                            enabled: !bridge.settings.configMutationBusy
                                            text: speechModelCard.speechModelStatus.resumable
                                                ? bridge.system.tr("settings.speech_model.resume")
                                                : bridge.system.tr("settings.speech_model.download")
                                            onClicked: bridge.settings.prepareSpeechModel()
                                        }
                                        PrimaryButton {
                                            visible: speechModelCard.speechModelStatus.canCancel
                                            danger: true
                                            text: bridge.system.tr("settings.speech_model.cancel")
                                            onClicked: bridge.settings.cancelSpeechModelPreparation()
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
                                    combo.onActivated: root.scheduleSave(true)
                                }
                                LabeledCombo {
                                    id: audioDevice
                                    objectName: "audioDeviceCombo"
                                    width: (parent.width-12)/2
                                    label: bridge.system.tr("settings.audio_device")
                                    model: root.snapshot.audioDevices || []
                                    combo.textRole: "label"; combo.valueRole: "value"
                                    combo.onActivated: root.scheduleSave(true)
                                }
                            }
                            LabeledField {
                                id: sttModelDir
                                width: parent.width
                                label: bridge.system.tr("settings.stt_model_dir")
                                field.maximumLength: root.textMaximum("providers.stt_model_dir", 4096)
                                field.onEditingFinished: root.scheduleSave(false)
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
                                        const maximum = root.minSpeechFramesMaximum()
                                        const current = parseInt(minSpeechFrames.text)
                                        if (isFinite(current) && current > maximum)
                                            minSpeechFrames.text = String(maximum)
                                        root.scheduleSave(true)
                                    }
                                }
                                LabeledField {
                                    id: vadAggressiveness
                                    objectName: "vadAggressivenessField"
                                    width:(parent.width-10)/2
                                    label: bridge.system.tr("settings.vad_aggressiveness")
                                    errorText: root.validationError("vadAggressiveness")
                                    field.validator: IntValidator {
                                        bottom: root.numericMinimum("audio.vad_aggressiveness", 0)
                                        top: root.numericMaximum("audio.vad_aggressiveness", 3)
                                    }
                                    field.onEditingFinished: root.scheduleSave(false)
                                }
                            }
                            Row {
                                width: parent.width; spacing: 10
                                LabeledField {
                                    id: speechStart
                                    objectName: "speechStartField"
                                    width:(parent.width-20)/3
                                    label: bridge.system.tr("settings.speech_start_threshold")
                                    errorText: root.validationError("speechStart")
                                    field.validator: DoubleValidator {
                                        bottom: root.numericMinimum("audio.speech_start_threshold", 0.1)
                                        top: root.numericMaximum("audio.speech_start_threshold", 1.0)
                                        decimals: 3
                                    }
                                    field.onEditingFinished: root.scheduleSave(false)
                                }
                                LabeledField {
                                    id: speechEnd
                                    objectName: "speechEndField"
                                    width:(parent.width-20)/3
                                    label: bridge.system.tr("settings.speech_end_threshold")
                                    errorText: root.validationError("speechEnd")
                                    field.validator: DoubleValidator {
                                        bottom: root.numericMinimum("audio.speech_end_threshold", 0.068)
                                        top: root.numericMaximum("audio.speech_end_threshold", 1.0)
                                        decimals: 3
                                    }
                                    field.onEditingFinished: root.scheduleSave(false)
                                }
                                LabeledField {
                                    id: minSpeechFrames
                                    objectName: "minSpeechFramesField"
                                    width:(parent.width-20)/3
                                    label: bridge.system.tr("settings.min_speech_frames")
                                    errorText: root.validationError("minSpeechFrames")
                                    field.validator: IntValidator {
                                        bottom: root.numericMinimum("audio.min_speech_frames", 5)
                                        top: root.minSpeechFramesMaximum()
                                    }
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
                            SectionTitle { width: parent.width; title: bridge.system.tr("settings.agent.title"); subtitle: bridge.system.tr("settings.agent.subtitle") }
                            LabeledCombo { id: agentMode; width: parent.width; label: bridge.system.tr("settings.agent_mode"); model: [{"label":bridge.system.tr("main.mode.chat"),"value":"chat"},{"label":bridge.system.tr("main.mode.agent"),"value":"agent"}]; combo.textRole:"label"; combo.valueRole:"value"; combo.onActivated: root.scheduleSave(true) }
                            Row {
                                width: parent.width
                                spacing: 10
                                LabeledField {
                                    id: workspace
                                    width: parent.width - chooseWorkspaceButton.width - 10
                                    label: bridge.system.tr("settings.agent_workspace")
                                    readOnly: true
                                    field.maximumLength: root.textMaximum("agent.workspace_root", 4096)
                                }
                                PrimaryButton {
                                    id: chooseWorkspaceButton
                                    objectName: "chooseWorkspaceButton"
                                    anchors.bottom: parent.bottom
                                    text: bridge.system.tr("common.browse")
                                    subtle: true
                                    onClicked: {
                                        const selected = bridge.settings.chooseWorkspaceFolder(workspace.text)
                                        if (selected) {
                                            workspace.text = selected
                                            root.scheduleSave(true)
                                        }
                                    }
                                }
                            }
                            LabeledField {
                                id: timeout
                                objectName: "agentTimeoutField"
                                width: parent.width
                                label: bridge.system.tr("settings.agent_timeout")
                                errorText: root.validationError("timeout")
                                field.validator: DoubleValidator {
                                    bottom: root.numericMinimum("agent.command_timeout_seconds", 0.001)
                                    top: root.numericMaximum("agent.command_timeout_seconds", 86400)
                                    decimals: 3
                                }
                                field.onEditingFinished: root.scheduleSave(false)
                            }
                            LabeledCombo {
                                id: permission; objectName: "agentPermissionField"; width: parent.width; label: bridge.system.tr("settings.agent_permission")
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
                                            text: bridge.system.trv("settings.permission_effective_for", {"cli": snapshot.agent.cli_name || snapshot.agent.cli_id || "Agent CLI"})
                                            color: Theme.text
                                            font.family: Theme.font
                                            font.pixelSize: 13
                                            font.weight: Font.DemiBold
                                        }
                                    }
                                    Text {
                                        objectName: "agentPermissionDetail"
                                        width: parent.width
                                        text: root.selectedPermissionOption().detail || bridge.system.tr("settings.permission_detail_missing")
                                        color: Theme.textMuted
                                        font.family: Theme.font
                                        font.pixelSize: 12
                                        lineHeight: 1.25
                                        wrapMode: Text.Wrap
                                    }
                                    Text {
                                        width: parent.width
                                        text: bridge.system.tr("settings.permission_workspace_rule")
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
                    PrimaryButton { text: bridge.system.tr("settings.run_diagnostics"); subtle: true; onClicked: { root.persist(); root.setupRequested() } }
                    PrimaryButton { text: bridge.system.tr("common.close"); subtle: true; onClicked: root.closeRequested() }
                }
            }
        }
    ]
}
