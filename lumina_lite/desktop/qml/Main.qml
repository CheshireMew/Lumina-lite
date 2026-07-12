import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "Theme.js" as Theme
import "components"
import "views"

ApplicationWindow {
    id: window
    objectName: "mainWindow"
    visible: false
    width: 1280
    height: 820
    minimumWidth: 900
    minimumHeight: 620
    color: Theme.bg0
    flags: Qt.Window | Qt.FramelessWindowHint
    property string overlay: bridge.setupWizardRequired ? "setup" : ""
    property bool motionOpen: false

    onClosing: close => {
        close.accepted = false
        bridge.windowAction("hide")
    }

    Rectangle {
        anchors.fill: parent
        gradient: Gradient {
            orientation: Gradient.Horizontal
            GradientStop { position:0; color:"#0A0D15" }
            GradientStop { position:0.52; color:"#12131E" }
            GradientStop { position:1; color:"#0D151A" }
        }
    }
    Image {
        id: customBackground
        anchors.fill: parent
        source: bridge.backgroundSource
        visible: source.toString().length > 0
        fillMode: Image.PreserveAspectCrop
        smooth: true
        asynchronous: true
    }
    Rectangle {
        anchors.fill: parent
        visible: customBackground.visible
        color: "#59080B12"
    }
    Rectangle { width:window.width*0.55;height:width;radius:width/2;x:-width*0.38;y:-height*0.48;color:"#0FA99AF8" }
    Rectangle { width:window.width*0.48;height:width;radius:width/2;x:window.width-width*0.42;y:window.height-height*0.36;color:"#0D76D5BF" }
    Rectangle { width:window.width*0.38;height:width;radius:width/2;x:window.width*0.30;y:window.height-height*0.18;color:"#0CE8799A" }

    Item {
        id: titleBar
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        height: 46
        z: 5

        MouseArea {
            anchors.fill: parent
            anchors.rightMargin: 150
            acceptedButtons: Qt.LeftButton
            onPressed: window.startSystemMove()
            onDoubleClicked: bridge.windowAction("maximize")
        }

        Row {
            anchors.left: parent.left
            anchors.leftMargin: 16
            anchors.verticalCenter: parent.verticalCenter
            spacing: 10
            Rectangle {
                width:28;height:28;radius:10
                color:"#20E8799A";border.width:1;border.color:"#45E8799A"
                Text { anchors.centerIn:parent;text:"✦";color:Theme.accent;font.pixelSize:13 }
            }
            Text { text:bridge.appName;color:Theme.text;font.family:Theme.font;font.pixelSize:13;font.weight:Font.DemiBold;anchors.verticalCenter:parent.verticalCenter }
            Rectangle { width:1;height:14;color:Theme.border;anchors.verticalCenter:parent.verticalCenter }
            Text { text:bridge.characterName;color:Theme.textMuted;font.family:Theme.font;font.pixelSize:11;anchors.verticalCenter:parent.verticalCenter }
        }

        Row {
            anchors.right: parent.right
            anchors.top: parent.top
            height: parent.height
            Repeater {
                model: [
                    {"glyph":"\uE921","action":"minimize"},
                    {"glyph":"\uE922","action":"maximize"},
                    {"glyph":"\uE8BB","action":"close"}
                ]
                Button {
                    width:50;height:titleBar.height;padding:0;hoverEnabled:true
                    contentItem:Text{text:modelData.glyph;color:Theme.textMuted;font.family:Theme.iconFont;font.pixelSize:11;horizontalAlignment:Text.AlignHCenter;verticalAlignment:Text.AlignVCenter}
                    background:Rectangle{color:parent.hovered?(modelData.action==="close"?"#B8D9475A":"#14FFFFFF"):"transparent"}
                    onClicked:bridge.windowAction(modelData.action)
                }
            }
        }
        Rectangle { anchors.left:parent.left;anchors.right:parent.right;anchors.bottom:parent.bottom;height:1;color:"#14FFFFFF" }
    }

    Surface {
        id: nav
        x: 14
        y: titleBar.height + 14
        width: 64
        height: window.height - titleBar.height - 28
        surfaceRadius: 24
        surfaceColor: "#B310141F"
        z: 4

        Column {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.topMargin: 10
            spacing: 7
            Item {
                width:parent.width;height:52
                Rectangle {
                    anchors.centerIn:parent;width:40;height:40;radius:14
                    gradient:Gradient{GradientStop{position:0;color:Theme.accent}GradientStop{position:1;color:Theme.lavender}}
                    Text{anchors.centerIn:parent;text:"L";color:"white";font.family:"Georgia";font.pixelSize:18;font.weight:Font.Bold}
                }
            }
            Rectangle { width:34;height:1;color:Theme.border;anchors.horizontalCenter:parent.horizontalCenter }
            IconButton { anchors.horizontalCenter:parent.horizontalCenter;glyph:"\uE8BD";label:bridge.tr("main.conversation");selected:window.overlay==="";onClicked:window.overlay="" }
            IconButton { anchors.horizontalCenter:parent.horizontalCenter;glyph:"\uE968";label:bridge.tr("main.ai_connections");selected:window.overlay==="connections";accentColor:Theme.mint;onClicked:window.overlay="connections" }
            IconButton { anchors.horizontalCenter:parent.horizontalCenter;glyph:"\uE8F1";label:bridge.tr("main.memory");selected:window.overlay==="memory";accentColor:Theme.gold;onClicked:window.overlay="memory" }
            IconButton { anchors.horizontalCenter:parent.horizontalCenter;glyph:"\uE9D9";label:bridge.tr("main.turn_state");selected:window.overlay==="state";accentColor:Theme.lavender;onClicked:window.overlay="state" }
            IconButton { anchors.horizontalCenter:parent.horizontalCenter;glyph:"\uE9D2";label:bridge.tr("main.logs");selected:window.overlay==="logs";accentColor:Theme.mint;onClicked:window.overlay="logs" }
            Item { width:1;height:8 }
            IconButton { anchors.horizontalCenter:parent.horizontalCenter;glyph:"\uE9D5";label:bridge.tr("main.motion");selected:window.motionOpen;accentColor:Theme.accent;onClicked:window.motionOpen=!window.motionOpen }
        }

        IconButton {
            anchors.horizontalCenter: parent.horizontalCenter
            anchors.bottom: parent.bottom
            anchors.bottomMargin: 10
            glyph: "\uE713"
            label: bridge.tr("main.settings")
            selected: window.overlay === "settings"
            onClicked: window.overlay = "settings"
        }
    }

    RowLayout {
        anchors.left: nav.right
        anchors.right: parent.right
        anchors.top: titleBar.bottom
        anchors.bottom: parent.bottom
        anchors.leftMargin: 14
        anchors.rightMargin: 16
        anchors.topMargin: 14
        anchors.bottomMargin: 16
        spacing: 14

        AvatarStage {
            Layout.fillHeight: true
            Layout.preferredWidth: Math.max(310, (window.width - nav.width - 72) * 0.37)
            Layout.minimumWidth: 280
        }
        ChatPane {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumWidth: 470
            onRequestHistory: window.overlay = "history"
        }
    }

    MotionDrawer {
        id: motionDrawer
        z: 20
        height: window.height - titleBar.height - 28
        y: titleBar.height + 14
        x: window.motionOpen ? window.width - width - 16 : window.width + 10
        onCloseRequested: window.motionOpen = false
        Behavior on x { NumberAnimation { duration:220;easing.type:Easing.OutCubic } }
    }

    Loader {
        id: overlayLoader
        anchors.fill: parent
        z: 30
        active: window.overlay.length > 0
        sourceComponent: {
            if (window.overlay === "settings") return settingsComponent
            if (window.overlay === "connections") return connectionsComponent
            if (window.overlay === "memory") return memoryComponent
            if (window.overlay === "state") return stateComponent
            if (window.overlay === "logs") return logsComponent
            if (window.overlay === "history") return historyComponent
            if (window.overlay === "setup") return setupComponent
            return null
        }
    }

    Component { id:settingsComponent; SettingsView { onCloseRequested:window.overlay=""; onSetupRequested:window.overlay="setup" } }
    Component { id:connectionsComponent; ConnectionsView { onCloseRequested:window.overlay="" } }
    Component { id:memoryComponent; MemoryView { onCloseRequested:window.overlay="" } }
    Component { id:stateComponent; StateView { onCloseRequested:window.overlay="" } }
    Component { id:logsComponent; LogView { onCloseRequested:window.overlay="" } }
    Component { id:historyComponent; HistoryView { onCloseRequested:window.overlay="" } }
    Component { id:setupComponent; SetupWizard { onCloseRequested:window.overlay=""; onOpenRequested:target => window.overlay=target } }

    Toast {
        z: 50
        anchors.right: parent.right
        anchors.top: titleBar.bottom
        anchors.margins: 18
        toastData: bridge.toast
    }
    PermissionDialog { anchors.fill:parent;z:60;prompt:bridge.permissionPrompt }

    Rectangle { x:0;y:0;width:5;height:parent.height;color:"transparent";z:100;MouseArea{anchors.fill:parent;cursorShape:Qt.SizeHorCursor;onPressed:window.startSystemResize(Qt.LeftEdge)} }
    Rectangle { anchors.right:parent.right;y:0;width:5;height:parent.height;color:"transparent";z:100;MouseArea{anchors.fill:parent;cursorShape:Qt.SizeHorCursor;onPressed:window.startSystemResize(Qt.RightEdge)} }
    Rectangle { x:0;y:0;width:parent.width;height:5;color:"transparent";z:100;MouseArea{anchors.fill:parent;cursorShape:Qt.SizeVerCursor;onPressed:window.startSystemResize(Qt.TopEdge)} }
    Rectangle { x:0;anchors.bottom:parent.bottom;width:parent.width;height:5;color:"transparent";z:100;MouseArea{anchors.fill:parent;cursorShape:Qt.SizeVerCursor;onPressed:window.startSystemResize(Qt.BottomEdge)} }
}
