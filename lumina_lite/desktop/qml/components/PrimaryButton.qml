import QtQuick
import QtQuick.Controls
import "../Theme.js" as Theme

Button {
    id: root
    property string glyph: ""
    property bool subtle: false
    property bool danger: false
    implicitHeight: 42
    implicitWidth: Math.max(96, contentItem.implicitWidth + 32)
    padding: 0
    hoverEnabled: true
    Accessible.name: text
    Accessible.role: Accessible.Button

    contentItem: Item {
        implicitWidth: buttonContent.implicitWidth
        implicitHeight: buttonContent.implicitHeight
        clip: true

        Row {
            id: buttonContent
            spacing: 8
            anchors.centerIn: parent
            Text {
                visible: root.glyph.length > 0
                text: root.glyph
                color: root.enabled ? Theme.text : Theme.textFaint
                font.family: Theme.iconFont
                font.pixelSize: 15
                anchors.verticalCenter: parent.verticalCenter
            }
            Text {
                text: root.text
                color: root.enabled ? Theme.text : Theme.textFaint
                font.family: Theme.font
                font.pixelSize: 13
                font.weight: Font.DemiBold
                anchors.verticalCenter: parent.verticalCenter
            }
        }
    }

    background: Rectangle {
        radius: Theme.radiusSmall + 2
        color: root.subtle
               ? (root.hovered ? "#18FFFFFF" : "#0DFFFFFF")
               : root.danger
                 ? (root.hovered ? "#D45C6674" : "#B84D5564")
                 : (root.hovered ? Theme.accentStrong : Theme.accent)
        border.width: root.activeFocus ? 2 : (root.subtle ? 1 : 0)
        border.color: root.activeFocus ? Theme.accent : Theme.border
        scale: root.down ? 0.97 : 1.0
        opacity: root.enabled ? 1 : 0.45
        Behavior on scale { NumberAnimation { duration: 110; easing.type: Easing.OutCubic } }
        Behavior on color { ColorAnimation { duration: 130 } }
    }
}
