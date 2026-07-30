import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme

FocusScope {
    id: root
    objectName: "permissionDialog"
    property var prompt: ({})
    readonly property int activeOptionIndex: {
        for (let index = 0; index < permissionOptions.count; ++index) {
            const option = permissionOptions.itemAt(index)
            if (option && option.activeFocus)
                return index
        }
        return -1
    }
    readonly property var activeOption: activeOptionIndex >= 0
                                        ? ((prompt.options || [])[activeOptionIndex] || ({}))
                                        : ({})
    readonly property string activeOptionText: activeOption.label || ""
    visible: !!(prompt && prompt.question_id)
    focus: visible
    Accessible.name: prompt.title || bridge.system.tr("main.agent_permission.title")
    Accessible.description: prompt.message || ""
    Accessible.role: Accessible.Dialog

    function focusFirstOption() {
        const first = permissionOptions.itemAt(0)
        if (first)
            first.forceActiveFocus()
    }

    function isDenyOption(value) {
        const normalized = String(value || "").toLowerCase()
        return normalized === "no" || normalized === "deny" || normalized === "reject" || normalized === "false"
    }

    function submitActiveOption() {
        const value = root.activeOption.value
        if (value !== undefined && value !== null && String(value).length > 0)
            bridge.agent.answerPermission(value)
    }

    onVisibleChanged: {
        if (visible)
            Qt.callLater(root.focusFirstOption)
    }
    onPromptChanged: {
        if (visible)
            Qt.callLater(root.focusFirstOption)
    }
    Keys.onEscapePressed: function(event) {
        bridge.agent.answerPermission("no")
        event.accepted = true
    }
    Keys.onReturnPressed: function(event) {
        root.submitActiveOption()
        event.accepted = true
    }
    Keys.onEnterPressed: function(event) {
        root.submitActiveOption()
        event.accepted = true
    }

    Rectangle {
        anchors.fill: parent
        color: "#C7080A10"
    }

    MouseArea {
        anchors.fill: parent
        acceptedButtons: Qt.AllButtons
    }

    Rectangle {
        width: 360
        height: 360
        radius: 180
        anchors.horizontalCenter: panel.horizontalCenter
        anchors.verticalCenter: panel.top
        color: "#12E8799A"
    }

    Surface {
        id: panel
        objectName: "permissionPanel"
        width: Math.min(560, parent.width - 48)
        height: Math.min(620, parent.height - 40)
        anchors.centerIn: parent
        elevated: true
        surfaceRadius: Theme.radiusLarge
        surfaceColor: "#F5181D2A"

        Rectangle {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.leftMargin: 28
            anchors.rightMargin: 28
            height: 2
            radius: 1
            gradient: Gradient {
                orientation: Gradient.Horizontal
                GradientStop { position: 0; color: "transparent" }
                GradientStop { position: 0.5; color: Theme.accent }
                GradientStop { position: 1; color: "transparent" }
            }
        }

        ColumnLayout {
            id: content
            anchors.fill: parent
            anchors.margins: 28
            spacing: 18

            RowLayout {
                Layout.fillWidth: true
                spacing: 14

                Rectangle {
                    Layout.preferredWidth: 48
                    Layout.preferredHeight: 48
                    radius: 16
                    color: "#22E8799A"
                    border.width: 1
                    border.color: "#58E8799A"

                    Text {
                        anchors.centerIn: parent
                        text: "\uE72E"
                        color: Theme.accent
                        font.family: Theme.iconFont
                        font.pixelSize: 20
                    }
                }

                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 3

                    Text {
                        Layout.fillWidth: true
                        text: bridge.system.tr("main.agent_permission.eyebrow")
                        color: Theme.accent
                        font.family: Theme.font
                        font.pixelSize: 11
                        font.weight: Font.DemiBold
                    }
                    Text {
                        Layout.fillWidth: true
                        text: root.prompt.title || bridge.system.tr("main.agent_permission.title")
                        color: Theme.text
                        font.family: Theme.font
                        font.pixelSize: 20
                        font.weight: Font.DemiBold
                    }
                }
            }

            ScrollView {
                id: permissionScroll
                objectName: "permissionScroll"
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                Column {
                    width: permissionScroll.availableWidth
                    spacing: 12

                    Row {
                        spacing: 8
                        Pill {
                            text: root.prompt.engine || "Agent CLI"
                            accentColor: Theme.gold
                        }
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            text: bridge.system.tr("main.agent_permission.request_source")
                            color: Theme.textFaint
                            font.family: Theme.font
                            font.pixelSize: 11
                        }
                    }

                    Text {
                        width: parent.width
                        text: root.prompt.message || bridge.system.tr("main.agent_permission.default_question")
                        color: Theme.text
                        font.family: Theme.font
                        font.pixelSize: 15
                        lineHeight: 1.25
                        wrapMode: Text.Wrap
                    }

                    Surface {
                        width: parent.width
                        height: detailColumn.implicitHeight + 28
                        visible: permissionDetail.text.length > 0 || workspacePath.text.length > 0
                        surfaceRadius: Theme.radius
                        surfaceColor: "#8F101520"

                        Column {
                            id: detailColumn
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.margins: 14
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: 8

                            Text {
                                visible: permissionDetail.text.length > 0
                                text: bridge.system.tr("main.agent_permission.action_detail")
                                color: Theme.textFaint
                                font.family: Theme.font
                                font.pixelSize: 10
                                font.weight: Font.DemiBold
                            }
                            TextEdit {
                                id: permissionDetail
                                objectName: "permissionActionDetail"
                                width: parent.width
                                visible: text.length > 0
                                text: root.prompt.detail || ""
                                color: Theme.text
                                readOnly: true
                                selectByMouse: true
                                selectionColor: Theme.accent
                                selectedTextColor: Theme.bg0
                                font.family: Theme.font
                                font.pixelSize: 12
                                wrapMode: TextEdit.WrapAnywhere
                            }
                            Rectangle {
                                width: parent.width
                                height: 1
                                visible: permissionDetail.text.length > 0 && workspacePath.text.length > 0
                                color: Theme.border
                            }
                            Text {
                                visible: workspacePath.text.length > 0
                                text: bridge.system.tr("main.agent_permission.workspace")
                                color: Theme.textFaint
                                font.family: Theme.font
                                font.pixelSize: 10
                                font.weight: Font.DemiBold
                            }
                            TextEdit {
                                id: workspacePath
                                objectName: "permissionWorkspacePath"
                                width: parent.width
                                visible: text.length > 0
                                text: root.prompt.workspace_root || ""
                                color: Theme.mint
                                readOnly: true
                                selectByMouse: true
                                selectionColor: Theme.mint
                                selectedTextColor: Theme.bg0
                                font.family: Theme.font
                                font.pixelSize: 11
                                wrapMode: TextEdit.WrapAnywhere
                            }
                        }
                    }
                }
            }

            Rectangle {
                Layout.fillWidth: true
                Layout.preferredHeight: 1
                color: Theme.border
            }

            RowLayout {
                Layout.fillWidth: true
                spacing: 10

                Repeater {
                    id: permissionOptions
                    objectName: "permissionOptionsRepeater"
                    model: (root.prompt.options || []).length
                    PrimaryButton {
                        required property int index
                        property var option: (root.prompt.options || [])[index] || ({})
                        objectName: "permissionOptionButton"
                        Layout.fillWidth: true
                        implicitHeight: 46
                        text: option.label || ""
                        glyph: root.isDenyOption(option.value) ? "\uE711" : "\uE73E"
                        subtle: root.isDenyOption(option.value)
                        danger: false
                        Accessible.description: root.prompt.message || ""
                        onClicked: bridge.agent.answerPermission(option.value)
                    }
                }
            }

            Text {
                Layout.fillWidth: true
                text: bridge.system.tr("main.agent_permission.once_hint")
                color: Theme.textFaint
                font.family: Theme.font
                font.pixelSize: 10
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
            }
        }
    }
}
