import QtQuick
import QtQuick.Controls
import "../Theme.js" as Theme

Item {
    id: root
    property string title: ""
    property string subtitle: ""
    property string statusText: ""
    property string glyph: "\uE713"
    property alias contentItem: content.data
    signal closeRequested()

    Rectangle {
        anchors.fill: parent
        color: "#A0080A10"
        MouseArea { anchors.fill: parent; onClicked: root.closeRequested() }
    }

    Surface {
        id: panel
        elevated: true
        width: Math.min(parent.width - 68, 1060)
        height: Math.min(parent.height - 58, 720)
        anchors.centerIn: parent
        surfaceRadius: Theme.radiusHero
        scale: 1

        // Consume otherwise-unhandled clicks inside the panel so they never
        // reach the dimming layer's click-to-close MouseArea.
        MouseArea { anchors.fill: parent }

        Column {
            anchors.fill: parent
            spacing: 0
            Item {
                width: parent.width
                height: 82
                Row {
                    anchors.left: parent.left
                    anchors.leftMargin: 26
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 14
                    Rectangle {
                        width: 42; height: 42; radius: 14
                        color: "#22E8799A"
                        border.width: 1
                        border.color: "#45E8799A"
                        Text {
                            anchors.centerIn: parent
                            text: root.glyph
                            color: Theme.accent
                            font.family: Theme.iconFont
                            font.pixelSize: 18
                        }
                    }
                    Column {
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 3
                        Text {
                            text: root.title
                            color: Theme.text
                            font.family: Theme.font
                            font.pixelSize: 20
                            font.weight: Font.DemiBold
                        }
                        Text {
                            text: root.subtitle
                            color: Theme.textMuted
                            font.family: Theme.font
                            font.pixelSize: 11
                        }
                    }
                }
                Pill {
                    visible: root.statusText.length > 0
                    anchors.right: closeButton.left
                    anchors.rightMargin: 10
                    anchors.verticalCenter: parent.verticalCenter
                    text: root.statusText
                    accentColor: Theme.warning
                }
                IconButton {
                    id: closeButton
                    anchors.right: parent.right
                    anchors.rightMargin: 20
                    anchors.verticalCenter: parent.verticalCenter
                    glyph: "\uE711"
                    label: bridge.system.tr("common.close")
                    onClicked: root.closeRequested()
                }
                Rectangle { anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom; height: 1; color: Theme.border }
            }
            Item {
                id: content
                width: parent.width
                height: parent.height - 82
            }
        }
    }
}
