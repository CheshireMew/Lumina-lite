import QtQuick
import QtQuick.Controls
import "../Theme.js" as Theme

FocusScope {
    id: root
    property string title: ""
    property string subtitle: ""
    property string statusText: ""
    property string glyph: "\uE713"
    property bool closeAllowed: true
    property bool closeOnBackdrop: true
    property bool closeOnEscape: true
    property alias contentItem: content.data
    signal closeRequested()
    signal closeBlocked()
    focus: visible
    Accessible.role: Accessible.Dialog
    Accessible.name: title
    Accessible.description: subtitle
    Accessible.focusable: true
    Accessible.focused: activeFocus

    function containsPanelItem(item) {
        let candidate = item
        while (candidate) {
            if (candidate === panel)
                return true
            candidate = candidate.parent
        }
        return false
    }

    function requestClose() {
        if (closeAllowed)
            closeRequested()
        else
            closeBlocked()
    }

    function forceClose() {
        closeRequested()
    }

    function containsOtherDialogItem(item) {
        let candidate = item
        while (candidate) {
            if (candidate !== root
                    && candidate.Accessible
                    && candidate.Accessible.role === Accessible.Dialog)
                return true
            candidate = candidate.parent
        }
        return false
    }

    function focusFirstInPanel(reason) {
        closeButton.forceActiveFocus(reason)
    }

    function focusLastInPanel(reason) {
        let candidate = closeButton
        let last = closeButton
        for (let count = 0; count < 512; ++count) {
            candidate = candidate.nextItemInFocusChain(true)
            if (!candidate || candidate === closeButton || !containsPanelItem(candidate))
                break
            if (candidate.activeFocusOnTab && candidate.visible && candidate.enabled)
                last = candidate
        }
        last.forceActiveFocus(reason)
    }

    function secureInitialFocus() {
        if (visible)
            focusRequestTimer.restart()
    }

    Component.onCompleted: secureInitialFocus()
    onVisibleChanged: secureInitialFocus()

    Connections {
        target: root.Window.window
        enabled: root.visible && target !== null
        function onActiveFocusItemChanged() {
            const activeItem = target ? target.activeFocusItem : null
            if (!root.containsPanelItem(activeItem)
                    && !root.containsOtherDialogItem(activeItem))
                focusRequestTimer.restart()
        }
    }

    Timer {
        id: focusRequestTimer
        interval: 0
        repeat: false
        onTriggered: {
            if (root.visible)
                root.focusFirstInPanel(Qt.TabFocusReason)
        }
    }

    Keys.priority: Keys.BeforeItem
    Keys.onPressed: event => {
        if (event.key === Qt.Key_Escape) {
            event.accepted = true
            if (root.closeOnEscape)
                root.requestClose()
            return
        }
        if (event.key !== Qt.Key_Tab && event.key !== Qt.Key_Backtab)
            return
        const forward = event.key !== Qt.Key_Backtab
            && !(event.modifiers & Qt.ShiftModifier)
        const activeItem = root.Window.window
            ? root.Window.window.activeFocusItem
            : null
        const nextItem = activeItem
            ? activeItem.nextItemInFocusChain(forward)
            : null
        if (containsPanelItem(nextItem))
            return
        event.accepted = true
        if (forward)
            focusFirstInPanel(Qt.TabFocusReason)
        else
            focusLastInPanel(Qt.BacktabFocusReason)
    }

    Rectangle {
        anchors.fill: parent
        color: "#A0080A10"
        MouseArea {
            anchors.fill: parent
            enabled: root.closeOnBackdrop
            onClicked: root.requestClose()
        }
    }

    Surface {
        id: panel
        objectName: "overlayPanel"
        elevated: true
        width: Math.min(parent.width - 68, 1060)
        height: Math.min(parent.height - 58, 720)
        anchors.centerIn: parent
        surfaceRadius: Theme.radiusHero
        scale: 1

        // Consume otherwise-unhandled clicks inside the panel so they never
        // reach the dimming layer's click-to-close MouseArea.
        MouseArea { anchors.fill: parent }

        Column {
            anchors.fill: parent
            spacing: 0
            Item {
                width: parent.width
                height: 82
                Row {
                    anchors.left: parent.left
                    anchors.leftMargin: 26
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 14
                    Rectangle {
                        width: 42; height: 42; radius: 14
                        color: "#22E8799A"
                        border.width: 1
                        border.color: "#45E8799A"
                        Text {
                            anchors.centerIn: parent
                            text: root.glyph
                            color: Theme.accent
                            font.family: Theme.iconFont
                            font.pixelSize: 18
                        }
                    }
                    Column {
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 3
                        Text {
                            text: root.title
                            color: Theme.text
                            font.family: Theme.font
                            font.pixelSize: 20
                            font.weight: Font.DemiBold
                        }
                        Text {
                            text: root.subtitle
                            color: Theme.textMuted
                            font.family: Theme.font
                            font.pixelSize: 11
                        }
                    }
                }
                Pill {
                    visible: root.statusText.length > 0
                    anchors.right: closeButton.left
                    anchors.rightMargin: 10
                    anchors.verticalCenter: parent.verticalCenter
                    text: root.statusText
                    accentColor: Theme.warning
                }
                IconButton {
                    id: closeButton
                    objectName: "overlayCloseButton"
                    anchors.right: parent.right
                    anchors.rightMargin: 20
                    anchors.verticalCenter: parent.verticalCenter
                    glyph: "\uE711"
                    label: I18n.tr("common.close")
                    onClicked: root.requestClose()
                }
                Rectangle { anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom; height: 1; color: Theme.border }
            }
            Item {
                id: content
                width: parent.width
                height: parent.height - 82
            }
        }
    }
}
