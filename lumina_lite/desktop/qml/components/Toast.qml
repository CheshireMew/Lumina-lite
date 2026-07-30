import QtQuick
import QtQuick.Controls
import "../Theme.js" as Theme

Surface {
    id: root
    property var toastData: ({})
    width: Math.min(420, parent ? parent.width - 40 : 420)
    height: Math.max(68, message.implicitHeight + 36)
    elevated: true
    surfaceRadius: 18
    visible: !!(toastData && toastData.message)

    Rectangle {
        width:4; height:parent.height-24; x:10; y:12; radius:2
        color: toastData.kind === "error" ? Theme.danger : Theme.mint
    }
    Column {
        x:26; y:14; width:parent.width-64; spacing:4
        Text { text:root.toastData.title || ""; color:Theme.text; font.family:Theme.font; font.pixelSize:12; font.weight:Font.DemiBold }
        Text { id:message; width:parent.width; text:root.toastData.message || ""; color:Theme.textMuted; font.family:Theme.font; font.pixelSize:11; wrapMode:Text.Wrap }
    }
    IconButton { anchors.right:parent.right; anchors.rightMargin:8; anchors.verticalCenter:parent.verticalCenter; glyph:"\uE711"; buttonSize:32; onClicked:bridge.system.clearToast() }
    Timer { running:root.visible; interval:5200; onTriggered:bridge.system.clearToast() }
}
