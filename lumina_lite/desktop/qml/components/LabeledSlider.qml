import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme

Column {
    id: root
    property string label: ""
    property alias control: control
    property alias value: control.value
    signal valueCommitted(real value)
    spacing: 5

    RowLayout {
        width: parent.width
        FormLabel { text: root.label; Layout.fillWidth: true }
        Text {
            text: Number(control.value).toFixed(2)
            color: Theme.textMuted
            font.family: Theme.font
            font.pixelSize: 11
        }
    }
    Slider {
        id: control
        width: parent.width
        from: -1.0
        to: 1.0
        stepSize: 0.01
        Accessible.name: root.label
        Accessible.role: Accessible.Slider
        onPressedChanged: {
            if (!pressed)
                root.valueCommitted(value)
        }
    }
}
