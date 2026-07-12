import QtQuick
import "../Theme.js" as Theme

Column {
    id: root
    height: titleText.implicitHeight + (subtitleText.visible ? spacing + subtitleText.implicitHeight : 0)
    property string title: ""
    property string subtitle: ""
    spacing: 4
    Text {
        id: titleText
        text: root.title
        color: Theme.text
        font.family: Theme.font
        font.pixelSize: 17
        font.weight: Font.DemiBold
    }
    Text {
        id: subtitleText
        visible: root.subtitle.length > 0
        width: root.width
        text: root.subtitle
        color: Theme.textMuted
        font.family: Theme.font
        font.pixelSize: 12
        wrapMode: Text.WordWrap
        lineHeight: 1.25
    }
}
