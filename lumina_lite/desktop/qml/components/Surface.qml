import QtQuick
import "../Theme.js" as Theme

Rectangle {
    id: root
    property bool elevated: false
    property color surfaceColor: elevated ? Theme.panelStrong : Theme.panel
    property real surfaceRadius: Theme.radiusLarge
    color: surfaceColor
    radius: surfaceRadius
    border.width: 1
    border.color: elevated ? Theme.borderStrong : Theme.border
}
