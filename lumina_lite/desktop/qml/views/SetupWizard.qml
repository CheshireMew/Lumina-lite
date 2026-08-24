import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../components"

OverlayShell {
    id: root
    objectName: "setupWizard"
    title: I18n.tr("setup.title")
    subtitle: I18n.tr("setup.subtitle")
    statusText: bridge.configuration.deferred
                ? I18n.tr("settings.changes_deferred.status") : ""
    glyph: "\uE9D9"
    closeOnBackdrop: false
    property int initialStep: 0
    property int step: Math.max(0, Math.min(4, initialStep))
    property var snapshot: ({})
    property var accountStatus: bridge.connections.agentAccountStatus
    property string connectionTestState: ""
    property string connectionTestMessage: ""
    signal openConnectionsRequested()
    signal openSettingsRequested(int tab)
    signal progressChanged(int currentStep)

    onStepChanged: progressChanged(step)

    function refresh() {
        snapshot = bridge.setup.diagnosticSnapshot()
    }

    function statusRows() {
        const chat = snapshot.chat || {}
        const execution = snapshot.execution || {}
        const accountAuth = root.accountStatus || {}
        const cli = snapshot.selected_cli || {}
        const workspace = snapshot.workspace || {}
        const cliPending = !!execution.required && !!cli.probing
        const authPending = !!execution.required && execution.auth_mode === "account"
                            && ["checking", "starting", "cancelling"].indexOf(accountAuth.phase) >= 0
        return [
            {
                "label": I18n.tr("setup.chat"),
                "ok": !!chat.verified,
                "pending": false,
                "detail": !chat.configured
                          ? I18n.tr("setup.not_configured")
                          : (chat.verified
                             ? I18n.tr("setup.chat_verified")
                             : I18n.tr("setup.chat_not_verified"))
            },
            {"label": I18n.tr("setup.cli"), "ok": !execution.required || !!cli.installed, "pending": cliPending, "detail": cliPending ? I18n.tr("setup.probing") : (cli.name || I18n.tr("setup.not_configured"))},
            {"label": I18n.tr("setup.execution"), "ok": !!execution.configured && (execution.auth_mode !== "account" || !!accountAuth.authenticated), "pending": authPending, "detail": authPending ? I18n.tr("setup.probing") : (execution.required ? (execution.auth_mode === "account" ? (accountAuth.phaseText || I18n.tr("setup.not_configured")) : (execution.name || I18n.tr("setup.not_configured"))) : I18n.tr("setup.optional"))},
            {"label": I18n.tr("setup.workspace"), "ok": !!snapshot.workspace_ok, "pending": false, "detail": workspace.path || I18n.tr("setup.not_configured")}
        ]
    }

    Component.onCompleted: {
        refresh()
        bridge.speech.refreshStatus()
    }
    Connections {
        target: bridge.connections
        function onOptionsChanged() { root.refresh() }
        function onConnectionTestFinished(ok, message) {
            root.connectionTestState = ok ? "ok" : "error"
            root.connectionTestMessage = message
            root.refresh()
        }
    }
    Connections {
        target: bridge.setup
        function onChanged() { root.refresh() }
        function onSetupCompletionFinished(ok, error) {
            if (ok) {
                root.step = 0
                root.closeRequested()
            }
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
                        model: [I18n.tr("setup.step.welcome"), I18n.tr("setup.step.diagnose"), I18n.tr("setup.step.agent"), I18n.tr("setup.step.voice"), I18n.tr("setup.step.finish")]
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
                    anchors.left: parent.left
                    anchors.top: parent.top
                    anchors.right: parent.right
                    anchors.bottom: setupFooter.top
                    anchors.margins: 24
                    anchors.bottomMargin: 16
                    spacing: 16

                    Column {
                        id: setupHeading
                        width: parent.width
                        spacing: 8
                        Text { text: root.step === 0 ? I18n.tr("setup.welcome.title") : root.step === 1 ? I18n.tr("setup.diagnose.title") : root.step === 2 ? I18n.tr("setup.agent.title") : root.step === 3 ? I18n.tr("setup.voice.title") : I18n.tr("setup.finish.title"); color:Theme.text;font.family:Theme.font;font.pixelSize:22;font.weight:Font.DemiBold }
                        Text { width:parent.width;text:root.step === 0 ? I18n.tr("setup.welcome.detail") : root.step === 1 ? I18n.tr("setup.diagnose.detail") : root.step === 2 ? I18n.tr("setup.agent.detail") : root.step === 3 ? I18n.tr("setup.voice.detail") : I18n.tr("setup.finish.detail");color:Theme.textMuted;font.family:Theme.font;font.pixelSize:13;wrapMode:Text.Wrap;lineHeight:1.3 }
                    }

                    ScrollView {
                        id: setupContentScroll
                        width: parent.width
                        height: parent.height - setupHeading.height - parent.spacing
                        clip: true
                        contentWidth: availableWidth

                        Column {
                            width: setupContentScroll.availableWidth
                            spacing: 16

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
                                            Text { text:modelData.pending ? "\uE895" : (modelData.ok ? "\uE73E" : "\uE711");color:modelData.pending ? Theme.textMuted : (modelData.ok ? Theme.mint : Theme.gold);font.family:Theme.iconFont;font.pixelSize:16;anchors.verticalCenter:parent.verticalCenter }
                                            Column { width:parent.width-50;spacing:3;anchors.verticalCenter:parent.verticalCenter; Text{text:modelData.label;color:Theme.text;font.family:Theme.font;font.pixelSize:13;font.weight:Font.DemiBold} Text{text:modelData.detail;color:Theme.textMuted;font.family:Theme.font;font.pixelSize:11;elide:Text.ElideMiddle;width:parent.width} }
                                        }
                                    }
                                }
                                Row {
                                    spacing: 10
                                    PrimaryButton { text:I18n.tr("setup.refresh"); subtle:true; onClicked:{bridge.connections.rescanCliCatalogs();root.refresh()} }
                                    PrimaryButton {
                                        text: bridge.connections.connectionTestBusy ? I18n.tr("connections.testing") : I18n.tr("setup.test_chat")
                                        enabled: !bridge.connections.connectionTestBusy
                                        onClicked: {
                                            root.connectionTestState = "running"
                                            root.connectionTestMessage = I18n.tr("setup.testing")
                                            bridge.connections.testActiveChatConnection()
                                        }
                                    }
                                    PrimaryButton { objectName:"setupOpenConnectionsButton"; text:I18n.tr("setup.open_connections"); subtle:true; onClicked:root.openConnectionsRequested() }
                                }
                                Text { visible:root.connectionTestMessage.length>0;width:parent.width;text:root.connectionTestMessage;color:root.connectionTestState==="ok"?Theme.mint:(root.connectionTestState==="error"?Theme.gold:Theme.textMuted);font.family:Theme.font;font.pixelSize:11;wrapMode:Text.Wrap }
                            }

                            Column {
                                width: parent.width
                                spacing: 12
                                visible: root.step === 2
                                Surface { width:parent.width;height:88; Column{anchors.fill:parent;anchors.margins:14;spacing:6;Text{text:I18n.trv("setup.permission", {"mode":root.snapshot.permission_label || I18n.tr("setup.not_configured")});color:Theme.text;font.family:Theme.font;font.pixelSize:14;font.weight:Font.DemiBold}Text{width:parent.width;text:I18n.tr("settings.permission_workspace_rule");color:Theme.gold;font.family:Theme.font;font.pixelSize:12;wrapMode:Text.Wrap}} }
                                AgentAccountCard {
                                    width: parent.width
                                    visible: !!(root.snapshot.execution || {}).required
                                             && (root.snapshot.execution || {}).auth_mode === "account"
                                    status: root.accountStatus
                                    onLoginRequested: bridge.connections.loginAgentAccount()
                                    onCancelRequested: bridge.connections.cancelAgentAccountLogin()
                                    onRefreshRequested: bridge.connections.refreshAgentAccountStatus()
                                }
                                Text { width:parent.width;text:I18n.tr("setup.outside_read_rule");color:Theme.textMuted;font.family:Theme.font;font.pixelSize:12;wrapMode:Text.Wrap }
                                PrimaryButton { objectName:"setupOpenAgentSettingsButton";text:I18n.tr("setup.open_agent_settings");subtle:true;onClicked:root.openSettingsRequested(3) }
                            }

                            Column {
                                width: parent.width
                                spacing: 12
                                visible: root.step === 3
                        Surface { width:parent.width;height:72; Row{anchors.fill:parent;anchors.margins:14;spacing:12;Text{text:"\uE720";color:Theme.accent;font.family:Theme.iconFont;font.pixelSize:18;anchors.verticalCenter:parent.verticalCenter}Text{text:I18n.trv("setup.mics", {"count":root.snapshot.audio_device_count || 0});color:Theme.text;font.family:Theme.font;font.pixelSize:13;anchors.verticalCenter:parent.verticalCenter}} }
                        Surface { width:parent.width;height:72; Row{anchors.fill:parent;anchors.margins:14;spacing:12;Text{text:"\uE767";color:Theme.mint;font.family:Theme.iconFont;font.pixelSize:18;anchors.verticalCenter:parent.verticalCenter}Text{text:I18n.trv("setup.voices", {"provider":root.snapshot.tts_provider_label || I18n.tr("setup.not_configured"), "count":root.snapshot.tts_voice_count || 0});color:Theme.text;font.family:Theme.font;font.pixelSize:13;anchors.verticalCenter:parent.verticalCenter}} }
                        Surface {
                            id: setupSpeechModelCard
                            width: parent.width
                            height: setupSpeechModelStatus.active ? 186 : ((setupSpeechModelStatus.error || "").length > 0 ? 180 : 150)
                            visible: root.snapshot.stt_provider === "sensevoice"
                            property var setupSpeechModelStatus: bridge.speech.status
                            surfaceColor: setupSpeechModelStatus.ready ? "#1648C9A9" : "#161F2430"
                            Column {
                                anchors.fill: parent
                                anchors.margins: 14
                                spacing: 8
                                Row {
                                    width: parent.width
                                    spacing: 10
                                    Text { width:parent.width-setupSpeechPhase.width-10;text:I18n.tr("settings.speech_model.title");color:Theme.text;font.family:Theme.font;font.pixelSize:13;font.weight:Font.DemiBold }
                                    Text { id:setupSpeechPhase;text:setupSpeechModelCard.setupSpeechModelStatus.phaseText || "";color:setupSpeechModelCard.setupSpeechModelStatus.ready ? Theme.mint : Theme.gold;font.family:Theme.font;font.pixelSize:11 }
                                }
                                Text { width:parent.width;text:I18n.tr("settings.speech_model.description");color:Theme.textMuted;font.family:Theme.font;font.pixelSize:11;wrapMode:Text.Wrap }
                                Text { width:parent.width;visible:(setupSpeechModelCard.setupSpeechModelStatus.error || "").length > 0;text:setupSpeechModelCard.setupSpeechModelStatus.error || "";color:Theme.gold;font.family:Theme.font;font.pixelSize:10;wrapMode:Text.Wrap }
                                ProgressBar {
                                    width: parent.width
                                    height: 8
                                    visible: setupSpeechModelCard.setupSpeechModelStatus.active
                                    from: 0
                                    to: 1
                                    value: setupSpeechModelCard.setupSpeechModelStatus.progress || 0
                                    Accessible.name: I18n.tr("settings.speech_model.title")
                                    Accessible.description: setupSpeechModelCard.setupSpeechModelStatus.progressText || ""
                                }
                                Row {
                                    spacing: 10
                                    Text { visible:setupSpeechModelCard.setupSpeechModelStatus.active;text:setupSpeechModelCard.setupSpeechModelStatus.progressText || "";color:Theme.textMuted;font.family:Theme.monoFont;font.pixelSize:10;anchors.verticalCenter:parent.verticalCenter }
                                    PrimaryButton {
                                        visible: setupSpeechModelCard.setupSpeechModelStatus.canDownload
                                        text: setupSpeechModelCard.setupSpeechModelStatus.resumable ? I18n.tr("settings.speech_model.resume") : I18n.tr("settings.speech_model.download")
                                        onClicked: bridge.speech.prepare()
                                    }
                                    PrimaryButton {
                                        visible: setupSpeechModelCard.setupSpeechModelStatus.canCancel
                                        danger: true
                                        text: I18n.tr("settings.speech_model.cancel")
                                        onClicked: bridge.speech.cancelPreparation()
                                    }
                                }
                            }
                        }
                                Text { width:parent.width;text:I18n.tr("setup.voice_optional");color:Theme.textMuted;font.family:Theme.font;font.pixelSize:12;wrapMode:Text.Wrap }
                                PrimaryButton { objectName:"setupOpenVoiceSettingsButton";text:I18n.tr("setup.open_voice_settings");subtle:true;onClicked:root.openSettingsRequested(2) }
                            }

                            Surface {
                                width: parent.width
                                height: 100
                                visible: root.step === 4
                                surfaceColor: root.snapshot.ready ? "#1848C9A9" : "#18E5B66A"
                                Column { anchors.fill:parent;anchors.margins:16;spacing:8; Text{text:root.snapshot.ready ? I18n.tr("setup.ready") : I18n.tr("setup.needs_attention");color:Theme.text;font.family:Theme.font;font.pixelSize:16;font.weight:Font.DemiBold} Text{width:parent.width;text:root.snapshot.ready ? I18n.tr("setup.finish_note_ready") : I18n.tr("setup.finish_note_unready");color:Theme.textMuted;font.family:Theme.font;font.pixelSize:12;wrapMode:Text.Wrap} }
                            }

                            Item { width:1;height:12 }
                        }
                    }
                }

                Row {
                    id: setupFooter
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    anchors.margins: 24
                    spacing: 10
                    PrimaryButton { text:I18n.tr("setup.previous");subtle:true;visible:root.step>0;onClicked:root.step-- }
                    PrimaryButton {
                        objectName: "setupPrimaryAction"
                        text: root.step < 4
                              ? I18n.tr("setup.next")
                              : (root.snapshot.ready
                                 ? I18n.tr("setup.complete")
                                 : I18n.tr("setup.defer_and_close"))
                        enabled: root.step < 4 || !bridge.configuration.busy
                        onClicked: {
                            if (root.step < 4) {
                                root.step++
                                root.refresh()
                            } else {
                                bridge.setup.complete()
                            }
                        }
                    }
                }
            }
        }
    ]
}
