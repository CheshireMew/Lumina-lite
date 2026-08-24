import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../components"

ColumnLayout {
    id: panel
    required property var controller
    property alias chatAssignmentControl: chatAssignment
    property alias executionCliControl: executionCli
    property alias authModeControl: authMode
    property alias executionAssignmentControl: executionAssignment
    signal installRequested()
    signal accountDetailsRequested()
    spacing: 16
    Surface {
        Layout.fillWidth: true
        Layout.preferredHeight: 220
        surfaceColor: "#701B202D"
        ColumnLayout {
            anchors.fill: parent
            anchors.margins: 16
            spacing: 10
            SectionTitle {
                Layout.fillWidth: true
                title: I18n.tr("connections.routing.title")
                subtitle: I18n.tr("connections.routing.subtitle")
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 12
                LabeledCombo {
                    id: chatAssignment
                    objectName: "chatAssignmentCombo"
                    Layout.fillWidth: true
                    Layout.preferredWidth: 240
                    label: I18n.tr("connections.routing.chat")
                    model: controller.chatChoices
                    combo.textRole: "label"
                    combo.valueRole: "value"
                    combo.onActivated: {
                        controller.updateRouting({"chat_profile_id": currentValue})
                        controller.saveRouting()
                    }
                }
                LabeledCombo {
                    id: executionCli
                    objectName: "executionCliCombo"
                    Layout.fillWidth: true
                    Layout.preferredWidth: 220
                    label: I18n.tr("connections.execution_cli")
                    model: controller.cliChoices
                    combo.textRole: "label"
                    combo.valueRole: "value"
                    combo.onActivated: {
                        controller.updateRouting({
                            "cli_id": currentValue,
                            "auth_mode": "",
                            "execution_profile_id": ""
                        })
                        routingSaveTimer.restart()
                    }
                }
                LabeledCombo {
                    id: authMode
                    objectName: "executionAuthCombo"
                    Layout.fillWidth: true
                    Layout.preferredWidth: 220
                    label: I18n.tr("connections.execution_auth")
                    model: controller.authChoices
                    combo.textRole: "label"
                    combo.valueRole: "value"
                    combo.onActivated: {
                        controller.updateRouting({"auth_mode": currentValue})
                        controller.saveRouting()
                    }
                }
                LabeledCombo {
                    id: executionAssignment
                    objectName: "executionProfileCombo"
                    Layout.fillWidth: true
                    Layout.preferredWidth: 260
                    label: I18n.tr("connections.routing.execution")
                    model: controller.executionChoices
                    combo.textRole: "label"
                    combo.valueRole: "value"
                    visible: controller.routingAuthMode === "api"
                    combo.onActivated: {
                        controller.updateRouting({"execution_profile_id": currentValue})
                        controller.saveRouting()
                    }
                }
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 10
                Text {
                    objectName: "executionCliStatus"
                    Layout.fillWidth: true
                    text: controller.cliStatusText()
                    color: controller.selectedCliInfo().probing ? Theme.textMuted : (controller.selectedCliInfo().installed ? Theme.accent : Theme.warning)
                    font.family: Theme.font
                    font.pixelSize: 12
                    elide: Text.ElideMiddle
                }
                PrimaryButton {
                    text: I18n.tr("connections.rescan_cli")
                    subtle: true
                    enabled: !controller.selectedCliInfo().probing
                    onClicked: {
                        controller.persistProfile()
                        bridge.connections.rescanCliCatalogs()
                    }
                }
                PrimaryButton {
                    text: I18n.tr("connections.install_cli")
                    subtle: true
                    visible: !controller.selectedCliInfo().installed && controller.selectedCliInfo().install_available
                    onClicked: {
                        controller.persistProfile()
                        controller.pendingInstallCli = controller.routingCliId
                        panel.installRequested()
                    }
                }
            }
            Text {
                Layout.fillWidth: true
                visible: controller.routingCliId === "lumina_cli"
                         || controller.extensionStatus.loading
                text: controller.extensionStatusText()
                color: controller.extensionStatus.verified
                       ? Theme.accent : Theme.textMuted
                font.family: Theme.font
                font.pixelSize: 11
                elide: Text.ElideRight
            }
        }
    }

    AgentAccountCard {
        id: compactAccountCard
        Layout.fillWidth: true
        Layout.preferredHeight: implicitHeight
        visible: controller.routingAuthMode === "account"
        compact: true
        status: controller.accountStatus
        onLoginRequested: controller.beginAccountLogin()
        onCancelRequested: bridge.connections.cancelAgentAccountLogin()
        onRefreshRequested: bridge.connections.refreshAgentAccountStatus()
        onDetailsRequested: panel.accountDetailsRequested()
    }
}
