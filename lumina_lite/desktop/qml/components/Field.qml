import QtQuick
import QtQuick.Controls
import "../Theme.js" as Theme

TextField {
    id: root
    property string label: ""
    color: Theme.text
    placeholderTextColor: Theme.textFaint
    selectionColor: Theme.accent
    selectedTextColor: Theme.bg0
    font.family: Theme.font
    font.pixelSize: 13
    leftPadding: 14
    rightPadding: 14
    implicitHeight: 42
    Accessible.name: label || placeholderText
    Accessible.role: Accessible.EditableText
    background: Rectangle {
        radius: Theme.radiusSmall + 2
        color: root.activeFocus ? "#16FFFFFF" : "#0CFFFFFF"
        border.width: 1
        border.color: root.activeFocus ? Theme.accent : Theme.border
        Behavior on color { ColorAnimation { duration: 120 } }
        Behavior on border.color { ColorAnimation { duration: 120 } }
    }
}
