import QtQuick
import QtQuick.Controls
import "../Theme.js" as Theme

Surface {
    id: root
    elevated: true
    clip: true
    property real avatarScale: 1.0
    property real avatarX: 0
    property real avatarY: 0
    property bool frameAIsFront: true
    property bool hasPresentedFrame: false
    property string displayedMotion: ""
    property string pendingSource: ""
    property var outgoingFrame: null
    property var incomingFrame: null

    function queueFrame(source, motion) {
        const value = source ? source.toString() : ""
        if (!value) return
        const front = frameAIsFront ? frameA : frameB
        if (front.status === Image.Ready && front.source.toString() === value) {
            displayedMotion = motion
            pendingSource = ""
            return
        }
        const target = frameAIsFront ? frameB : frameA
        pendingSource = value
        target.requestedMotion = motion
        if (target.status === Image.Ready && target.source.toString() === value)
            presentFrame(target)
        else
            target.source = value
    }

    function presentFrame(frame) {
        if (frame.status !== Image.Ready || frame.source.toString() !== pendingSource)
            return
        const outgoing = frameAIsFront ? frameA : frameB
        const motionChanged = hasPresentedFrame && displayedMotion.length > 0
                              && frame.requestedMotion !== displayedMotion
        pendingSource = ""
        displayedMotion = frame.requestedMotion
        hasPresentedFrame = true
        if (motionChanged) {
            outgoingFrame = outgoing
            incomingFrame = frame
            frame.opacity = 0
            frameAIsFront = frame === frameA
            motionCrossfade.restart()
        } else {
            motionCrossfade.stop()
            outgoing.opacity = 0
            frame.opacity = 1
            frameAIsFront = frame === frameA
        }
    }

    Component.onCompleted: {
        const state = bridge.avatarView()
        avatarScale = state.scale || 1.0
        avatarX = state.offset_x || 0
        avatarY = state.offset_y || 0
        queueFrame(bridge.avatarSource, bridge.avatarMotion)
    }

    Connections {
        target: bridge
        function onAvatarFrameChanged() {
            root.queueFrame(bridge.avatarSource, bridge.avatarMotion)
        }
    }

    Rectangle {
        width: parent.width * 0.88
        height: width
        radius: width / 2
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.verticalCenter: parent.verticalCenter
        color: "#13A99AF8"
        border.width: 1
        border.color: "#12FFFFFF"
    }
    Rectangle {
        width: parent.width * 0.60
        height: width
        radius: width / 2
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.verticalCenter: parent.verticalCenter
        color: "#18E8799A"
    }
    Repeater {
        model: [
            {"x": 0.12, "y": 0.17, "s": 4, "c": Theme.gold},
            {"x": 0.80, "y": 0.13, "s": 3, "c": Theme.lavender},
            {"x": 0.87, "y": 0.52, "s": 5, "c": Theme.accent},
            {"x": 0.16, "y": 0.68, "s": 3, "c": Theme.mint}
        ]
        Rectangle {
            x: root.width * modelData.x
            y: root.height * modelData.y
            width: modelData.s
            height: modelData.s
            radius: width / 2
            color: modelData.c
            opacity: 0.72
        }
    }

    Item {
        id: avatarLayer
        width: root.width - 30
        height: root.height - 74
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 18
        transform: [
            Translate { x: root.avatarX; y: root.avatarY },
            Scale {
                origin.x: avatarLayer.width * bridge.avatarAnchorX
                origin.y: avatarLayer.height * bridge.avatarAnchorY
                xScale: root.avatarScale
                yScale: root.avatarScale
            }
        ]

        Image {
            id: frameA
            objectName: "avatarFrameA"
            property string requestedMotion: ""
            anchors.fill: parent
            asynchronous: true
            cache: true
            fillMode: Image.PreserveAspectFit
            smooth: true
            mipmap: true
            opacity: 0
            onStatusChanged: root.presentFrame(frameA)
        }
        Image {
            id: frameB
            objectName: "avatarFrameB"
            property string requestedMotion: ""
            anchors.fill: parent
            asynchronous: true
            cache: true
            fillMode: Image.PreserveAspectFit
            smooth: true
            mipmap: true
            opacity: 0
            onStatusChanged: root.presentFrame(frameB)
        }
    }

    ParallelAnimation {
        id: motionCrossfade
        NumberAnimation {
            target: root.outgoingFrame
            property: "opacity"
            to: 0
            duration: 100
            easing.type: Easing.InOutCubic
        }
        NumberAnimation {
            target: root.incomingFrame
            property: "opacity"
            to: 1
            duration: 100
            easing.type: Easing.InOutCubic
        }
    }

    MouseArea {
        anchors.fill: parent
        acceptedButtons: Qt.LeftButton
        cursorShape: pressed ? Qt.ClosedHandCursor : Qt.OpenHandCursor
        property real startX
        property real startY
        property real originX
        property real originY
        onPressed: mouse => {
            startX = mouse.x
            startY = mouse.y
            originX = root.avatarX
            originY = root.avatarY
        }
        onPositionChanged: mouse => {
            if (!pressed) return
            root.avatarX = originX + mouse.x - startX
            root.avatarY = originY + mouse.y - startY
        }
        onReleased: bridge.saveAvatarView(root.avatarX, root.avatarY, root.avatarScale)
        onDoubleClicked: {
            root.avatarX = 0
            root.avatarY = 0
            root.avatarScale = 1
            bridge.saveAvatarView(0, 0, 1)
        }
        onWheel: wheel => {
            const factor = wheel.angleDelta.y > 0 ? 1.08 : 0.925
            root.avatarScale = Math.max(0.55, Math.min(2.4, root.avatarScale * factor))
            bridge.saveAvatarView(root.avatarX, root.avatarY, root.avatarScale)
        }
    }

    Column {
        anchors.left: parent.left
        anchors.leftMargin: 20
        anchors.top: parent.top
        anchors.topMargin: 18
        spacing: 5
        Text {
            text: bridge.characterName
            color: Theme.text
            font.family: Theme.font
            font.pixelSize: 18
            font.weight: Font.DemiBold
        }
        Row {
            spacing: 7
            Rectangle {
                width: 7; height: 7; radius: 4
                color: Theme.statusColor(bridge.statusKind)
                anchors.verticalCenter: parent.verticalCenter
            }
            Text {
                text: bridge.avatarMotion + " · " + bridge.statusText
                color: Theme.textMuted
                font.family: Theme.font
                font.pixelSize: 11
            }
        }
    }

    PrimaryButton {
        objectName: "modeToggleButton"
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.margins: 18
        text: bridge.agentMode ? bridge.tr("main.mode.agent") : bridge.tr("main.mode.chat")
        subtle: !bridge.agentMode
        enabled: !bridge.turnRunning
        implicitHeight: 34
        implicitWidth: Math.max(104, contentItem.implicitWidth + 28)
        onClicked: bridge.toggleTaskMode()
        ToolTip.visible: hovered
        ToolTip.text: bridge.agentMode ? bridge.tr("main.mode.agent.tooltip") : bridge.tr("main.mode.chat.tooltip")
    }
}
