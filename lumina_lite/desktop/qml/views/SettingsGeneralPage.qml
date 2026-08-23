import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../components"

ScrollView {
    id: page
    required property var controller
    property alias languageControl: language
    property alias dataDirField: dataDir
    property alias backgroundField: background
    property alias alwaysOnTopToggle: alwaysOnTop
    property alias memoryPathField: memoryPath
    property alias recentLimitField: recentLimit
    signal clearHistoryRequested()

    function load(snapshot) {
        background.text = snapshot.desktop.backgroundImage || ""
        alwaysOnTop.checked = !!snapshot.desktop.avatarAlwaysOnTop
        dataDir.text = snapshot.app.dataDir || ""
        memoryPath.text = snapshot.memory.path || ""
        recentLimit.text = String(snapshot.memory.recentTurnLimit)
    }

    function patch() {
        return {
            "app": {"language": language.currentValue || controller.snapshot.app.language},
            "desktop": {
                "background_image": background.text.trim(),
                "avatar_always_on_top": alwaysOnTop.checked
            },
            "memory": {
                "path": memoryPath.text.trim(),
                "recent_turn_limit": parseInt(recentLimit.text)
            }
        }
    }

    function validationErrors() {
        const errors = {}
        const raw = recentLimit.text.trim()
        const value = Number(raw)
        const minimum = controller.numericMinimum("memory.recent_turn_limit")
        const maximum = controller.numericMaximum("memory.recent_turn_limit")
        if (raw.length === 0 || !isFinite(value) || Math.floor(value) !== value
                || value < minimum || value > maximum)
            errors.recentLimit = bridge.system.trv(
                "settings.validation.integer_range",
                {"field": recentLimit.label, "minimum": String(minimum), "maximum": String(maximum)}
            )
        return errors
    }
    clip: true
    Column {
        width: page.width - 44
        spacing: 16
        SectionTitle { width: parent.width; title: bridge.system.tr("settings.general.title"); subtitle: bridge.system.tr("settings.general.subtitle") }
        Surface {
            id: setupAttentionCard
            objectName: "setupAttentionCard"
            width: parent.width
            height: setupAttentionColumn.implicitHeight + 32
            visible: !!controller.snapshot.setupStatus
                     && !controller.snapshot.setupStatus.ready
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
                    text: controller.setupAttentionText()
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
                        controller.persist()
                        controller.setupRequested()
                    }
                }
            }
        }
        Surface {
            width: parent.width
            height: recoveryText.implicitHeight + 34
            visible: !!(controller.snapshot.recovery && controller.snapshot.recovery.visible)
            surfaceColor: "#22E9B96E"
            border.color: "#52E9B96E"
            Text {
                id: recoveryText
                x: 16; y: 16; width: parent.width - 32
                text: controller.snapshot.recovery ? controller.snapshot.recovery.text : ""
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
            combo.onActivated: controller.scheduleSave(true)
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
                            controller.scheduleSave(true)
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
                        controller.scheduleSave(true)
                    }
                }
            }
        }
        Row {
            width: parent.width; spacing: 12
            FormLabel { text: bridge.system.tr("settings.avatar_always_on_top"); anchors.verticalCenter: parent.verticalCenter }
            Toggle { id: alwaysOnTop; label:bridge.system.tr("settings.avatar_always_on_top"); onToggled: controller.scheduleSave(true) }
        }
        LabeledField {
            id: memoryPath
            width: parent.width
            label: bridge.system.tr("settings.memory_path")
            field.maximumLength: controller.textMaximum("memory.path")
            field.onEditingFinished: controller.scheduleSave(false)
        }
        LabeledField {
            id: recentLimit
            objectName: "recentLimitField"
            width: parent.width
            label: bridge.system.tr("settings.recent_turn_limit")
            errorText: controller.validationError("recentLimit")
            field.validator: IntValidator {
                bottom: controller.numericMinimum("memory.recent_turn_limit")
                top: controller.numericMaximum("memory.recent_turn_limit")
            }
            field.onEditingFinished: controller.scheduleSave(false)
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
                    Text { width: parent.width; text: (controller.snapshot.diagnostics || {}).logPath || ""; color: Theme.textMuted; font.family: Theme.font; font.pixelSize: 11; elide: Text.ElideMiddle }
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
                        onClicked: page.clearHistoryRequested()
                    }
                }
            }
        }
        Item { width: 1; height: 72 }
    }
}
