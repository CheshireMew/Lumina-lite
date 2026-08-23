import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../components"

ScrollView {
    id: page
    required property var controller
    property alias agentModeControl: agentMode
    property alias workspaceField: workspace
    property alias timeoutField: timeout
    property alias permissionControl: permission

    function load(snapshot) {
        workspace.text = snapshot.agent.workspace_root || ""
        timeout.text = String(snapshot.agent.command_timeout_seconds)
    }

    function patch() {
        return {
            "agent": {
                "mode": agentMode.currentValue || controller.snapshot.agent.mode,
                "workspace_root": workspace.text.trim(),
                "command_timeout_seconds": parseFloat(timeout.text),
                "permission_mode": permission.currentValue || controller.snapshot.agent.permission_mode
            }
        }
    }

    function validationErrors() {
        const errors = {}
        const raw = timeout.text.trim()
        const value = Number(raw)
        const minimum = controller.numericMinimum("agent.command_timeout_seconds")
        const maximum = controller.numericMaximum("agent.command_timeout_seconds")
        if (raw.length === 0 || !isFinite(value) || value < minimum || value > maximum)
            errors.timeout = bridge.system.trv(
                "settings.validation.number_range",
                {"field": timeout.label, "minimum": String(minimum), "maximum": String(maximum)}
            )
        return errors
    }
    clip: true
    Column {
        width: page.width - 44
        spacing: 16
        SectionTitle { width: parent.width; title: bridge.system.tr("settings.agent.title"); subtitle: bridge.system.tr("settings.agent.subtitle") }
        LabeledCombo { id: agentMode; width: parent.width; label: bridge.system.tr("settings.agent_mode"); model: [{"label":bridge.system.tr("main.mode.chat"),"value":"chat"},{"label":bridge.system.tr("main.mode.agent"),"value":"agent"}]; combo.textRole:"label"; combo.valueRole:"value"; combo.onActivated: controller.scheduleSave(true) }
        Row {
            width: parent.width
            spacing: 10
            LabeledField {
                id: workspace
                width: parent.width - chooseWorkspaceButton.width - 10
                label: bridge.system.tr("settings.agent_workspace")
                readOnly: true
                field.maximumLength: controller.textMaximum("agent.workspace_root")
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
                        controller.scheduleSave(true)
                    }
                }
            }
        }
        LabeledField {
            id: timeout
            objectName: "agentTimeoutField"
            width: parent.width
            label: bridge.system.tr("settings.agent_timeout")
            errorText: controller.validationError("timeout")
            field.validator: DoubleValidator {
                bottom: controller.numericMinimum("agent.command_timeout_seconds")
                top: controller.numericMaximum("agent.command_timeout_seconds")
                decimals: 3
            }
            field.onEditingFinished: controller.scheduleSave(false)
        }
        LabeledCombo {
            id: permission; objectName: "agentPermissionField"; width: parent.width; label: bridge.system.tr("settings.agent_permission")
            model: controller.snapshot.agent.permission_options || []
            combo.textRole:"label"; combo.valueRole:"value"
            combo.onActivated: controller.scheduleSave(true)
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
                        text: bridge.system.trv("settings.permission_effective_for", {"cli": controller.snapshot.agent.cli_name || controller.snapshot.agent.cli_id || "Agent CLI"})
                        color: Theme.text
                        font.family: Theme.font
                        font.pixelSize: 13
                        font.weight: Font.DemiBold
                    }
                }
                Text {
                    objectName: "agentPermissionDetail"
                    width: parent.width
                    text: controller.selectedPermissionOption().detail || bridge.system.tr("settings.permission_detail_missing")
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
