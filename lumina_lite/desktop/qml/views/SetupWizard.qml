import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../components"

OverlayShell {
    id: root
    objectName: "setupWizard"
    title: bridge.tr("setup.title")
    subtitle: bridge.tr("setup.subtitle")
    glyph: "\uE9D9"
    property int step: 0
    property var snapshot: ({})
    property string connectionTestState: ""
    property string connectionTestMessage: ""
    signal openRequested(string target)

    function refresh() {
        snapshot = bridge.setupDiagnosticSnapshot()
    }

    function statusRows() {
        const chat = snapshot.chat || {}
        const execution = snapshot.execution || {}
        const accountAuth = snapshot.account_auth || {}
        const cli = snapshot.selected_cli || {}
        const workspace = snapshot.workspace || {}
        return [
            {"label": bridge.tr("setup.chat"), "ok": !!chat.configured, "detail": chat.name || chat.profile_id || "-"},
            {"label": bridge.tr("setup.cli"), "ok": !execution.required || !!cli.installed, "detail": cli.name || execution.cli_id || "-"},
            {"label": bridge.tr("setup.execution"), "ok": !!execution.configured && (execution.auth_mode !== "account" || !!accountAuth.authenticated), "detail": execution.required ? (accountAuth.detail || execution.name || execution.auth_mode || "-") : bridge.tr("setup.optional")},
            {"label": bridge.tr("setup.workspace"), "ok": !!snapshot.workspace_ok, "detail": workspace.path || "-"}
        ]
    }

    Component.onCompleted: refresh()
    Connections {
        target: bridge
        function onConnectionTestFinished(ok, message) {
            root.connectionTestState = ok ? "ok" : "error"
            root.connectionTestMessage = message
            root.refresh()
        }
    }

    contentItem: [
        RowLayout {
            anchors.fill: parent
            anchors.margins: 18
            spacing: 16

            Surface {
                Layout.preferredWidth: 210
                Layout.fillHeight: true
                surfaceColor: "#80111620"
                Column {
                    anchors.fill: parent
                    anchors.margins: 12
                    spacing: 8
                    Repeater {
                        model: [bridge.tr("setup.step.welcome"), bridge.tr("setup.step.diagnose"), bridge.tr("setup.step.agent"), bridge.tr("setup.step.voice"), bridge.tr("setup.step.finish")]
                        Rectangle {
                            width: parent.width
                            height: 44
                            radius: 12
                            color: index === root.step ? "#20E8799A" : "transparent"
                            border.width: index === root.step ? 1 : 0
                            border.color: "#35E8799A"
                            Row {
                                anchors.fill: parent
                                anchors.margins: 10
                                spacing: 10
                                Rectangle { width:22;height:22;radius:11;color:index <= root.step ? Theme.accent : Theme.panelSoft; Text { anchors.centerIn:parent;text:String(index+1);color:Theme.text;font.pixelSize:11 } }
                                Text { text:modelData;color:index === root.step ? Theme.text : Theme.textMuted;font.family:Theme.font;font.pixelSize:12;anchors.verticalCenter:parent.verticalCenter }
                            }
                        }
                    }
                }
            }

            Surface {
                Layout.fillWidth: true
                Layout.fillHeight: true
                surfaceColor: "#B010141F"

                Column {
                    anchors.fill: parent
                    anchors.margins: 24
                    spacing: 16

                    Column {
                        width: parent.width
                        spacing: 8
                        Text { text: root.step === 0 ? bridge.tr("setup.welcome.title") : root.step === 1 ? bridge.tr("setup.diagnose.title") : root.step === 2 ? bridge.tr("setup.agent.title") : root.step === 3 ? bridge.tr("setup.voice.title") : bridge.tr("setup.finish.title"); color:Theme.text;font.family:Theme.font;font.pixelSize:22;font.weight:Font.DemiBold }
                        Text { width:parent.width;text:root.step === 0 ? bridge.tr("setup.welcome.detail") : root.step === 1 ? bridge.tr("setup.diagnose.detail") : root.step === 2 ? bridge.tr("setup.agent.detail") : root.step === 3 ? bridge.tr("setup.voice.detail") : bridge.tr("setup.finish.detail");color:Theme.textMuted;font.family:Theme.font;font.pixelSize:13;wrapMode:Text.Wrap;lineHeight:1.3 }
                    }

                    Column {
                        width: parent.width
                        spacing: 10
                        visible: root.step === 1
                        Repeater {
                            model: root.statusRows()
                            Surface {
                                width: parent.width
                                height: 58
                                Row {
                                    anchors.fill: parent
                                    anchors.margins: 14
                                    spacing: 12
                                    Text { text:modelData.ok ? "\uE73E" : "\uE711";color:modelData.ok ? Theme.mint : Theme.gold;font.family:Theme.iconFont;font.pixelSize:16;anchors.verticalCenter:parent.verticalCenter }
                                    Column { width:parent.width-50;spacing:3;anchors.verticalCenter:parent.verticalCenter; Text{text:modelData.label;color:Theme.text;font.family:Theme.font;font.pixelSize:13;font.weight:Font.DemiBold} Text{text:modelData.detail;color:Theme.textMuted;font.family:Theme.font;font.pixelSize:11;elide:Text.ElideMiddle;width:parent.width} }
                                }
                            }
                        }
                        Row {
                            spacing: 10
                            PrimaryButton { text:bridge.tr("setup.refresh"); subtle:true; onClicked:root.refresh() }
                            PrimaryButton {
                                text: bridge.tr("setup.test_chat")
                                onClicked: {
                                    root.connectionTestState = "running"
                                    root.connectionTestMessage = bridge.tr("setup.testing")
                                    bridge.testActiveChatConnection()
                                }
                            }
                            PrimaryButton { text:bridge.tr("setup.open_connections"); subtle:true; onClicked:root.openRequested("connections") }
                        }
                        Text { visible:root.connectionTestMessage.length>0;width:parent.width;text:root.connectionTestMessage;color:root.connectionTestState==="ok"?Theme.mint:(root.connectionTestState==="error"?Theme.gold:Theme.textMuted);font.family:Theme.font;font.pixelSize:11;wrapMode:Text.Wrap }
                    }

                    Column {
                        width: parent.width
                        spacing: 12
                        visible: root.step === 2
                        Surface { width:parent.width;height:88; Column{anchors.fill:parent;anchors.margins:14;spacing:6;Text{text:bridge.tr("setup.permission", {"mode":root.snapshot.permission_mode || "plan"});color:Theme.text;font.family:Theme.font;font.pixelSize:14;font.weight:Font.DemiBold}Text{width:parent.width;text:bridge.tr("settings.permission_workspace_rule");color:Theme.gold;font.family:Theme.font;font.pixelSize:12;wrapMode:Text.Wrap}} }
                        Text { width:parent.width;text:bridge.tr("setup.outside_read_rule");color:Theme.textMuted;font.family:Theme.font;font.pixelSize:12;wrapMode:Text.Wrap }
                        PrimaryButton { text:bridge.tr("setup.open_settings");subtle:true;onClicked:root.openRequested("settings") }
                    }

                    Column {
                        width: parent.width
                        spacing: 12
                        visible: root.step === 3
                        Surface { width:parent.width;height:72; Row{anchors.fill:parent;anchors.margins:14;spacing:12;Text{text:"\uE720";color:Theme.accent;font.family:Theme.iconFont;font.pixelSize:18;anchors.verticalCenter:parent.verticalCenter}Text{text:bridge.tr("setup.mics", {"count":root.snapshot.audio_device_count || 0});color:Theme.text;font.family:Theme.font;font.pixelSize:13;anchors.verticalCenter:parent.verticalCenter}} }
                        Surface { width:parent.width;height:72; Row{anchors.fill:parent;anchors.margins:14;spacing:12;Text{text:"\uE767";color:Theme.mint;font.family:Theme.iconFont;font.pixelSize:18;anchors.verticalCenter:parent.verticalCenter}Text{text:bridge.tr("setup.voices", {"provider":root.snapshot.tts_provider || "none", "count":root.snapshot.tts_voice_count || 0});color:Theme.text;font.family:Theme.font;font.pixelSize:13;anchors.verticalCenter:parent.verticalCenter}} }
                        Text { width:parent.width;text:bridge.tr("setup.voice_optional");color:Theme.textMuted;font.family:Theme.font;font.pixelSize:12;wrapMode:Text.Wrap }
                        PrimaryButton { text:bridge.tr("setup.open_settings");subtle:true;onClicked:root.openRequested("settings") }
                    }

                    Surface {
                        width: parent.width
                        height: 100
                        visible: root.step === 4
                        surfaceColor: root.snapshot.ready ? "#1848C9A9" : "#18E5B66A"
                        Column { anchors.fill:parent;anchors.margins:16;spacing:8; Text{text:root.snapshot.ready ? bridge.tr("setup.ready") : bridge.tr("setup.needs_attention");color:Theme.text;font.family:Theme.font;font.pixelSize:16;font.weight:Font.DemiBold} Text{width:parent.width;text:bridge.tr("setup.finish_note");color:Theme.textMuted;font.family:Theme.font;font.pixelSize:12;wrapMode:Text.Wrap} }
                    }

                    Item { width:1;height:1;Layout.fillHeight:true }
                }

                Row {
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    anchors.margins: 24
                    spacing: 10
                    PrimaryButton { text:bridge.tr("setup.previous");subtle:true;visible:root.step>0;onClicked:root.step-- }
                    PrimaryButton {
                        text: root.step < 4 ? bridge.tr("setup.next") : bridge.tr("setup.complete")
                        onClicked: {
                            if (root.step < 4) {
                                root.step++
                                root.refresh()
                            } else if (bridge.completeSetupWizard()) {
                                root.closeRequested()
                            }
                        }
                    }
                }
            }
        }
    ]
}
