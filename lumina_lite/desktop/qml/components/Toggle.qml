import QtQuick
import QtQuick.Controls
import "../Theme.js" as Theme

Switch {
    id: root
    property string label: ""
    Accessible.name: label
    Accessible.role: Accessible.CheckBox
    indicator: Rectangle {
        implicitWidth: 42
        implicitHeight: 24
        x: root.leftPadding
        y: parent.height / 2 - height / 2
        radius: 12
        color: root.checked ? Theme.accent : "#20FFFFFF"
        border.width: root.activeFocus ? 2 : 1
        border.color: root.activeFocus ? Theme.accent : (root.checked ? "#70E8799A" : Theme.border)
        Rectangle {
            x: root.checked ? parent.width - width - 3 : 3
            y: 3
            width: 18
            height: 18
            radius: 9
            color: Theme.text
            Behavior on x { NumberAnimation { duration: 150; easing.type: Easing.OutCubic } }
        }
    }
}
