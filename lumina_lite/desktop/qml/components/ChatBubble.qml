import QtQuick
import "../Theme.js" as Theme

Item {
    id: root
    property var message
    property bool mine: message && message.role === "user"
    property bool notice: message && message.role === "system"
    property bool typing: message && message.role === "assistant" && message.state === "typing"
    implicitHeight: bubble.height + 10

    Rectangle {
        id: bubble
        width: Math.min(root.width * (root.notice ? 0.90 : 0.76), Math.max(170, contentColumn.implicitWidth + 34))
        height: contentColumn.implicitHeight + 24
        anchors.right: root.mine ? parent.right : undefined
        anchors.left: root.mine ? undefined : parent.left
        radius: root.notice ? 15 : 19
        color: root.mine
               ? "#2B2944"
               : root.notice
                 ? "#B51A202D"
                 : "#D51C202B"
        border.width: 1
        border.color: root.mine
                      ? "#45A99AF8"
                      : root.notice
                        ? "#42E4C98C"
                        : "#2CE8799A"

        Column {
            id: contentColumn
            x: 16
            y: 11
            width: bubble.width - 32
            spacing: 6
            Row {
                width: parent.width
                spacing: 7
                Rectangle {
                    width: 6
                    height: 6
                    radius: 3
                    color: Theme.roleColor(root.message ? root.message.role : "assistant")
                    anchors.verticalCenter: parent.verticalCenter
                }
                Text {
                    text: root.message ? root.message.speaker : ""
                    color: Theme.roleColor(root.message ? root.message.role : "assistant")
                    font.family: Theme.font
                    font.pixelSize: 11
                    font.weight: Font.DemiBold
                }
            }
            TextEdit {
                id: messageBody
                objectName: "chatMessageBody"
                width: parent.width
                visible: !root.typing
                text: root.message ? root.message.content : ""
                color: Theme.text
                readOnly: true
                selectByMouse: true
                selectionColor: Theme.accent
                selectedTextColor: Theme.bg0
                font.family: Theme.font
                font.pixelSize: 14
                wrapMode: TextEdit.Wrap
                textFormat: TextEdit.MarkdownText
                Accessible.name: (root.message ? root.message.speaker + ": " + root.message.content : "")
                Accessible.role: Accessible.StaticText
                onLinkActivated: link => bridge.system.openMessageLink(link)
            }
            Item {
                visible: root.typing
                width: 46
                height: visible ? 18 : 0
                Accessible.name: bridge.system.tr("main.typing")

                Row {
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 6
                    Repeater {
                        model: 3
                        Rectangle {
                            width: 7
                            height: 7
                            radius: 3.5
                            color: Theme.accent
                            opacity: 0.28

                            SequentialAnimation on opacity {
                                running: root.typing
                                loops: Animation.Infinite
                                PauseAnimation { duration: index * 140 }
                                NumberAnimation { to: 1.0; duration: 260; easing.type: Easing.OutCubic }
                                NumberAnimation { to: 0.28; duration: 260; easing.type: Easing.InCubic }
                                PauseAnimation { duration: (2 - index) * 140 }
                            }
                        }
                    }
                }
            }
        }
    }
}
