import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme

Surface {
    id: root
    elevated: true
    signal requestHistory()
    clip: true

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        Item {
            Layout.fillWidth: true
            Layout.preferredHeight: 74
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 22
                anchors.rightMargin: 16
                spacing: 12
                Column {
                    Layout.fillWidth: true
                    spacing: 3
                    Text {
                        text: bridge.conversationTitle
                        color: Theme.text
                        font.family: Theme.font
                        font.pixelSize: 16
                        font.weight: Font.DemiBold
                    }
                    Text {
                        text: bridge.conversationSubtitle
                        color: Theme.textMuted
                        font.family: Theme.font
                        font.pixelSize: 11
                    }
                }
                Pill {
                    visible: bridge.statusKind !== "idle"
                    text: bridge.statusText
                    accentColor: Theme.statusColor(bridge.statusKind)
                }
                IconButton {
                    glyph: "\uE81C"
                    label: bridge.tr("history.button")
                    buttonSize: 40
                    onClicked: root.requestHistory()
                }
            }
            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                height: 1
                color: Theme.border
            }
        }

        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true

            ListView {
                id: messageList
                anchors.fill: parent
                anchors.leftMargin: 20
                anchors.rightMargin: 14
                anchors.topMargin: 12
                anchors.bottomMargin: 10
                spacing: 6
                clip: true
                model: bridge.messages
                delegate: ChatBubble {
                    width: messageList.width - 8
                    message: modelData
                }
                ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }
                footer: Item { width: 1; height: 8 }
                onCountChanged: Qt.callLater(() => positionViewAtEnd())
            }

            PrimaryButton {
                visible: bridge.hasEarlierHistory
                anchors.horizontalCenter: parent.horizontalCenter
                anchors.top: parent.top
                anchors.topMargin: 8
                text: bridge.tr("history.load_earlier")
                subtle: true
                implicitHeight: 34
                onClicked: bridge.loadEarlierHistory()
            }

            PrimaryButton {
                visible: bridge.viewingHistory
                anchors.horizontalCenter: parent.horizontalCenter
                anchors.bottom: parent.bottom
                anchors.bottomMargin: 8
                text: bridge.tr("history.return_latest")
                subtle: true
                implicitHeight: 34
                onClicked: bridge.showLatestHistory()
            }
        }

        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: composer.implicitHeight + 22
            color: "#9E121722"
            border.width: 1
            border.color: Theme.border

            RowLayout {
                id: composer
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                anchors.leftMargin: 16
                anchors.rightMargin: 14
                spacing: 8

                TextArea {
                    id: input
                    objectName: "messageComposer"
                    Accessible.name: bridge.tr("main.message_input")
                    Layout.fillWidth: true
                    Layout.minimumHeight: 46
                    Layout.maximumHeight: 112
                    placeholderText: bridge.trv("main.input.placeholder", {"display_name": bridge.characterName})
                    color: Theme.text
                    placeholderTextColor: Theme.textFaint
                    selectionColor: Theme.accent
                    selectedTextColor: Theme.bg0
                    wrapMode: TextArea.Wrap
                    font.family: Theme.font
                    font.pixelSize: 14
                    leftPadding: 14
                    rightPadding: 14
                    topPadding: 12
                    bottomPadding: 10
                    background: Rectangle {
                        radius: 15
                        color: input.activeFocus ? "#18FFFFFF" : "#0DFFFFFF"
                        border.width: 1
                        border.color: input.activeFocus ? "#60E8799A" : Theme.border
                    }
                    Keys.onReturnPressed: event => {
                        if (event.modifiers & Qt.ShiftModifier) {
                            input.insert(input.cursorPosition, "\n")
                        } else if (bridge.sendMessage(input.text)) {
                            input.clear()
                        }
                        event.accepted = true
                    }
                }

                IconButton {
                    glyph: "\uE722"
                    label: bridge.tr("main.attach_files")
                    enabled: bridge.agentMode && !bridge.turnRunning
                    onClicked: bridge.attachFiles()
                }
                IconButton {
                    glyph: bridge.voiceActive ? "\uE765" : "\uE720"
                    label: bridge.tr("main.voice.input")
                    selected: bridge.voiceActive
                    accentColor: Theme.mint
                    onClicked: bridge.toggleVoice()
                }
                IconButton {
                    visible: bridge.turnRunning
                    glyph: "\uE71A"
                    label: bridge.tr("main.interrupt")
                    accentColor: Theme.danger
                    onClicked: bridge.interruptTurn()
                }
                PrimaryButton {
                    visible: !bridge.turnRunning
                    glyph: "\uE724"
                    text: bridge.tr("main.send")
                    enabled: input.text.trim().length > 0
                    implicitWidth: 82
                    onClicked: {
                        if (bridge.sendMessage(input.text)) input.clear()
                    }
                }
            }
        }
    }

    Connections {
        target: bridge
        function onComposerInsertRequested(text) {
            input.text = input.text.length ? input.text + "\n" + text : text
            input.forceActiveFocus()
        }
    }
}
