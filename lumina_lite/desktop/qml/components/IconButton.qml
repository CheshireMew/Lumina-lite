import QtQuick
import QtQuick.Controls
import "../Theme.js" as Theme

Button {
    id: root
    property string glyph: ""
    property string label: ""
    property bool selected: false
    property color accentColor: Theme.accent
    property int buttonSize: 42
    width: buttonSize
    height: buttonSize
    padding: 0
    hoverEnabled: true
    Accessible.name: label
    Accessible.role: Accessible.Button

    contentItem: Text {
        text: root.glyph
        color: root.enabled
               ? (root.selected ? Theme.text : (root.hovered ? Theme.text : Theme.textMuted))
               : Theme.textFaint
        font.family: Theme.iconFont
        font.pixelSize: Math.round(root.buttonSize * 0.42)
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
    }

    background: Rectangle {
        radius: width / 2
        color: root.selected
               ? Qt.rgba(root.accentColor.r, root.accentColor.g, root.accentColor.b, 0.24)
               : (root.hovered ? "#14FFFFFF" : "transparent")
        border.width: root.activeFocus ? 2 : (root.selected ? 1 : 0)
        border.color: root.activeFocus ? Theme.accent : Qt.rgba(root.accentColor.r, root.accentColor.g, root.accentColor.b, 0.52)
        scale: root.down ? 0.94 : 1.0
        Behavior on scale { NumberAnimation { duration: 110; easing.type: Easing.OutCubic } }
        Behavior on color { ColorAnimation { duration: 130 } }
    }

    ToolTip.visible: root.hovered && root.label.length > 0
    ToolTip.text: root.label
    ToolTip.delay: 450
}
