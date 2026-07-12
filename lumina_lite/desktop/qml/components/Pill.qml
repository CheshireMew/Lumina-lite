import QtQuick
import "../Theme.js" as Theme

Rectangle {
    id: root
    property alias text: label.text
    property color accentColor: Theme.lavender
    implicitWidth: label.implicitWidth + 18
    implicitHeight: 26
    radius: height / 2
    color: Qt.rgba(accentColor.r, accentColor.g, accentColor.b, 0.12)
    border.width: 1
    border.color: Qt.rgba(accentColor.r, accentColor.g, accentColor.b, 0.32)
    Text {
        id: label
        anchors.centerIn: parent
        color: root.accentColor
        font.family: Theme.font
        font.pixelSize: 11
        font.weight: Font.DemiBold
    }
}
