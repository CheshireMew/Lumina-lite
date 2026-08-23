import QtQuick
import QtQuick.Controls
import "../Theme.js" as Theme

Surface {
    id: root
    property bool open: false
    signal closeRequested()
    width: 300
    surfaceRadius: Theme.radiusLarge
    elevated: true

    Column {
        anchors.fill: parent
        anchors.margins: 18
        spacing: 10
        Row {
            width: parent.width
            Text { text:bridge.system.tr("motion.title"); color:Theme.text; font.family:Theme.font; font.pixelSize:17; font.weight:Font.DemiBold; anchors.verticalCenter:parent.verticalCenter }
            Item { width:parent.width - parent.children[0].width - close.width; height:1 }
            IconButton { id:close; glyph:"\uE711"; label:bridge.system.tr("common.close"); onClicked:root.closeRequested() }
        }
        Text { width:parent.width; text:bridge.system.tr("motion.help"); color:Theme.textMuted; font.family:Theme.font; font.pixelSize:11; lineHeight:1.25; wrapMode:Text.Wrap }
        Repeater {
            model: bridge.avatar.motionOptions
            Button {
                id: motionButton
                width:parent.width; height:46; hoverEnabled:true
                text: modelData.label
                Accessible.name: text
                contentItem: Row {
                    leftPadding: 12
                    spacing: 10
                    Text { text:modelData.glyph; color:Theme.lavender; font.family:Theme.iconFont; font.pixelSize:15; anchors.verticalCenter:parent.verticalCenter }
                    Text { text:modelData.label; color:Theme.text; font.family:Theme.font; font.pixelSize:13; anchors.verticalCenter:parent.verticalCenter }
                }
                background: Rectangle { radius:12; color:motionButton.hovered?"#18A99AF8":"#0BFFFFFF"; border.width:1; border.color:motionButton.hovered?"#38A99AF8":Theme.border; scale:motionButton.down?0.97:1; Behavior on scale{NumberAnimation{duration:110;easing.type:Easing.OutCubic}} }
                onClicked: bridge.avatar.playMotion(modelData.motion)
            }
        }
    }
}
