import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../components"

OverlayShell {
    id: root
    objectName: "continuityView"
    title: I18n.tr("continuity.title")
    subtitle: I18n.tr("continuity.subtitle")
    glyph: "\uE823"
    closeOnBackdrop: false
    property int tab: 0
    property string editingProfileId: ""
    readonly property var continuity: bridge.continuity.continuitySnapshot || ({})
    readonly property var settings: continuity.settings || ({})
    readonly property var commitments: continuity.commitments || []
    readonly property var reviews: continuity.reviews || []
    readonly property var timeline: continuity.timeline || []
    readonly property var workspaceState: bridge.continuity.workspaceProfilesSnapshot || ({})
    readonly property var profiles: workspaceState.profiles || []
    readonly property var cliOptions: workspaceState.cli_options || []
    readonly property var executionProfileOptions: [{"label":I18n.tr("continuity.workspace.execution.account"),"value":""}].concat(workspaceState.execution_profile_options || [])
    readonly property var restorePreview: bridge.continuity.restorePreview || ({})
    statusText: bridge.continuity.busy ? I18n.tr("common.loading") : ""

    Component.onCompleted: bridge.continuity.refresh()

    function clearProfileEditor() {
        editingProfileId = ""
        profileName.clear()
        profileRoot.clear()
        profileDescription.clear()
        profileCli.currentIndex = indexFor(profileCli.model, (workspaceState.defaults || {}).cli_id || "lumina_cli")
        profileExecution.currentIndex = indexFor(profileExecution.model, (workspaceState.defaults || {}).execution_profile_id || "")
    }

    function indexFor(model, value) {
        for (let index=0; index<model.length; ++index)
            if ((model[index].value || "") === (value || "")) return index
        return 0
    }

    function selectedCliDefinition() {
        const index = profileCli.currentIndex
        return index >= 0 && index < cliOptions.length ? cliOptions[index] : ({"auth_modes":[],"permission_modes":[]})
    }

    function editProfile(item) {
        editingProfileId = item.profile_id || ""
        profileName.text = item.name || ""
        profileRoot.text = item.workspace_root || ""
        profileDescription.text = item.description || ""
        profileCli.currentIndex = indexFor(profileCli.model, item.cli_id || "")
        profileAuth.currentIndex = indexFor(profileAuth.model, item.auth_mode || "")
        profilePermission.currentIndex = indexFor(profilePermission.model, item.permission_mode || "")
        profileExecution.currentIndex = indexFor(profileExecution.model, item.execution_profile_id || "")
    }

    contentItem: [
        ConfirmDialog {
            id: restoreDialog
            parent: Overlay.overlay
            anchors.centerIn: parent
            width: Math.min(580, parent.width - 40)
            title: I18n.tr("continuity.restore.confirm.title")
            message: I18n.tr("continuity.restore.confirm.detail")
                + "\n\n"
                + I18n.trv("continuity.restore.counts", {
                    add: (root.restorePreview.counts || {}).add || 0,
                    change: (root.restorePreview.counts || {}).change || 0,
                    same: (root.restorePreview.counts || {}).same || 0,
                    conflict: (root.restorePreview.counts || {}).conflict || 0
                })
            acceptText: I18n.tr("continuity.restore.action")
            destructive: true
            onAccepted: bridge.continuity.restoreSelectedBackup()
            onRejected: bridge.continuity.clearRestorePreview()
        },
        Connections {
            target: bridge.continuity
            function onChanged() {
                if ((root.restorePreview.manifest_digest || "").length > 0
                        && !restoreDialog.opened)
                    restoreDialog.open()
            }
        },
        RowLayout {
            anchors.fill: parent
            anchors.margins: 18
            spacing: 16

            Surface {
                Layout.preferredWidth: 196
                Layout.fillHeight: true
                surfaceColor: "#80111620"
                Column {
                    anchors.fill: parent
                    anchors.margins: 10
                    spacing: 5
                    Repeater {
                        model: [
                            {"label": I18n.tr("continuity.commitments"), "glyph":"\uE823"},
                            {"label": I18n.tr("continuity.reviews"), "glyph":"\uE9D2"},
                            {"label": I18n.tr("continuity.workspaces"), "glyph":"\uE838"},
                            {"label": I18n.tr("continuity.data"), "glyph":"\uE74E"},
                            {"label": I18n.tr("continuity.preferences"), "glyph":"\uE713"}
                        ]
                        Button {
                            id: tabButton
                            width: parent.width
                            height: 46
                            hoverEnabled: true
                            contentItem: Row {
                                leftPadding: 10
                                spacing: 10
                                Text { text:modelData.glyph; color:index===root.tab?Theme.accent:Theme.textMuted; font.family:Theme.iconFont; font.pixelSize:15; anchors.verticalCenter:parent.verticalCenter }
                                Text { text:modelData.label; color:index===root.tab?Theme.text:Theme.textMuted; font.family:Theme.font; font.pixelSize:13; font.weight:index===root.tab?Font.DemiBold:Font.Normal; anchors.verticalCenter:parent.verticalCenter }
                            }
                            background: Rectangle { radius:12; color:index===root.tab?"#20E8799A":(tabButton.hovered?"#10FFFFFF":"transparent"); border.width:index===root.tab?1:0; border.color:"#35E8799A" }
                            onClicked: root.tab = index
                        }
                    }
                    Item { width:1; height:12 }
                    PrimaryButton { width:parent.width; text:I18n.tr("continuity.refresh"); glyph:"\uE72C"; subtle:true; onClicked:bridge.continuity.refresh() }
                }
            }

            Surface {
                Layout.fillWidth: true
                Layout.fillHeight: true
                surfaceColor: "#65111620"
                StackLayout {
                    id: pages
                    anchors.fill: parent
                    anchors.margins: 20
                    currentIndex: root.tab

                    ScrollView {
                        clip: true
                        Column {
                            width: pages.width - 44
                            spacing: 14
                            SectionTitle { width:parent.width; title:I18n.tr("continuity.commitments"); subtitle:I18n.tr("continuity.commitments.detail") }
                            Surface {
                                width: parent.width
                                height: commitmentForm.implicitHeight + 30
                                surfaceColor: "#461A2230"
                                ColumnLayout {
                                    id: commitmentForm
                                    anchors.fill: parent
                                    anchors.margins: 15
                                    spacing: 9
                                    TextField { id:commitmentTitle; Layout.fillWidth:true; placeholderText:I18n.tr("continuity.commitment.title") }
                                    TextArea { id:commitmentNotes; Layout.fillWidth:true; Layout.preferredHeight:64; placeholderText:I18n.tr("continuity.commitment.notes"); wrapMode:TextEdit.Wrap }
                                    RowLayout {
                                        Layout.fillWidth: true
                                        TextField { id:commitmentDue; Layout.fillWidth:true; placeholderText:I18n.tr("continuity.commitment.due") }
                                        TextField { id:commitmentReminder; Layout.fillWidth:true; placeholderText:I18n.tr("continuity.commitment.remind") }
                                        ComboBox {
                                            id: commitmentKind
                                            Layout.preferredWidth: 126
                                            textRole: "label"
                                            valueRole: "value"
                                            model: [
                                                {"label":I18n.tr("continuity.kind.task"),"value":"task"},
                                                {"label":I18n.tr("continuity.kind.reminder"),"value":"reminder"},
                                                {"label":I18n.tr("continuity.kind.anniversary"),"value":"anniversary"}
                                            ]
                                        }
                                        ComboBox {
                                            id: recurrence
                                            Layout.preferredWidth: 126
                                            textRole: "label"
                                            valueRole: "value"
                                            model: [
                                                {"label":I18n.tr("continuity.recurrence.none"),"value":"none"},
                                                {"label":I18n.tr("continuity.recurrence.daily"),"value":"daily"},
                                                {"label":I18n.tr("continuity.recurrence.weekly"),"value":"weekly"},
                                                {"label":I18n.tr("continuity.recurrence.monthly"),"value":"monthly"},
                                                {"label":I18n.tr("continuity.recurrence.yearly"),"value":"yearly"}
                                            ]
                                        }
                                        PrimaryButton {
                                            text: I18n.tr("continuity.commitment.add")
                                            enabled: commitmentTitle.text.trim().length > 0 && !bridge.continuity.busy
                                            onClicked: {
                                                bridge.continuity.createCommitment(commitmentTitle.text, commitmentNotes.text, commitmentDue.text, commitmentReminder.text, recurrence.currentValue || "none", commitmentKind.currentValue || "task")
                                                commitmentTitle.clear(); commitmentNotes.clear(); commitmentDue.clear(); commitmentReminder.clear()
                                            }
                                        }
                                    }
                                }
                            }
                            Repeater {
                                model: root.commitments
                                Surface {
                                    width: parent.width
                                    height: commitmentItem.implicitHeight + 28
                                    surfaceColor: modelData.status === "pending" ? "#40352D1A" : (modelData.status === "active" ? "#401F2936" : "#2D1A2230")
                                    RowLayout {
                                        id: commitmentItem
                                        anchors.fill: parent
                                        anchors.margins: 14
                                        spacing: 12
                                        ColumnLayout {
                                            Layout.fillWidth: true
                                            spacing: 4
                                            Text { Layout.fillWidth:true; text:modelData.title || ""; color:Theme.text; font.family:Theme.font; font.pixelSize:14; font.weight:Font.DemiBold; wrapMode:Text.Wrap }
                                            Text { Layout.fillWidth:true; visible:(modelData.notes || "").length>0; text:modelData.notes || ""; color:Theme.textMuted; font.family:Theme.font; font.pixelSize:12; wrapMode:Text.Wrap }
                                            Text { Layout.fillWidth:true; text:(modelData.remind_display || modelData.due_display || I18n.tr("continuity.unscheduled")) + " · " + I18n.tr("continuity.kind." + (modelData.kind || "task")) + ((modelData.recurrence || "none")!=="none" ? " · " + I18n.tr("continuity.recurrence." + modelData.recurrence) : ""); color:Theme.textFaint; font.family:Theme.font; font.pixelSize:10; elide:Text.ElideRight }
                                        }
                                        Pill { text:I18n.tr("continuity.status." + (modelData.status || "active")); accentColor:modelData.status==="pending"?Theme.gold:(modelData.status==="active"?Theme.mint:(modelData.status==="completed"?Theme.lavender:Theme.textFaint)) }
                                        PrimaryButton { visible:modelData.status==="pending"; text:I18n.tr("continuity.confirm"); onClicked:bridge.continuity.setCommitmentStatus(modelData.commitment_id,"active") }
                                        PrimaryButton { visible:modelData.status==="active"; text:I18n.tr("continuity.complete"); subtle:true; onClicked:bridge.continuity.setCommitmentStatus(modelData.commitment_id,"completed") }
                                        PrimaryButton { visible:modelData.status==="active"; text:I18n.tr("continuity.snooze"); subtle:true; onClicked:bridge.continuity.snoozeCommitment(modelData.commitment_id) }
                                        PrimaryButton { visible:modelData.status==="active"; text:I18n.tr("continuity.agent.run"); subtle:true; onClicked:bridge.continuity.runCommitmentWithAgent(modelData.commitment_id,modelData.title || "") }
                                        PrimaryButton { visible:modelData.status==="completed"; text:I18n.tr("continuity.reopen"); subtle:true; onClicked:bridge.continuity.setCommitmentStatus(modelData.commitment_id,"active") }
                                        PrimaryButton { visible:modelData.status==="archived"; text:I18n.tr("continuity.restore_item"); subtle:true; onClicked:bridge.continuity.setCommitmentStatus(modelData.commitment_id,"active") }
                                        PrimaryButton { visible:modelData.status!=="archived"; text:I18n.tr("continuity.archive"); subtle:true; danger:true; onClicked:bridge.continuity.setCommitmentStatus(modelData.commitment_id,"archived") }
                                    }
                                }
                            }
                            Text { width:parent.width; visible:root.commitments.length===0; text:I18n.tr("continuity.commitments.empty"); color:Theme.textMuted; font.family:Theme.font; font.pixelSize:13; horizontalAlignment:Text.AlignHCenter }
                        }
                    }

                    ScrollView {
                        clip: true
                        Column {
                            width: pages.width - 44
                            spacing: 14
                            SectionTitle { width:parent.width; title:I18n.tr("continuity.reviews"); subtitle:I18n.tr("continuity.reviews.detail") }
                            Repeater {
                                model: root.reviews
                                Surface {
                                    width: parent.width
                                    height: reviewItem.implicitHeight + 30
                                    surfaceColor: "#401A2230"
                                    ColumnLayout {
                                        id: reviewItem
                                        anchors.fill: parent
                                        anchors.margins: 15
                                        spacing: 8
                                        Text { Layout.fillWidth:true; text:(modelData.period_start || "").slice(0,10) + " — " + (modelData.period_end || "").slice(0,10); color:Theme.accent; font.family:Theme.font; font.pixelSize:11 }
                                        Text { Layout.fillWidth:true; text:modelData.content || ""; color:Theme.text; font.family:Theme.font; font.pixelSize:13; wrapMode:Text.Wrap; textFormat:Text.PlainText }
                                        RowLayout {
                                            Layout.alignment: Qt.AlignRight
                                            PrimaryButton { visible:modelData.status==="pending"; text:I18n.tr("continuity.review.confirm"); onClicked:bridge.continuity.setReviewStatus(modelData.review_id,"confirmed") }
                                            PrimaryButton { visible:modelData.status!=="archived"; text:I18n.tr("continuity.archive"); subtle:true; danger:true; onClicked:bridge.continuity.setReviewStatus(modelData.review_id,"archived") }
                                        }
                                    }
                                }
                            }
                            Text { width:parent.width; visible:root.reviews.length===0; text:I18n.tr("continuity.reviews.empty"); color:Theme.textMuted; font.family:Theme.font; font.pixelSize:13; horizontalAlignment:Text.AlignHCenter }
                            SectionTitle { width:parent.width; title:I18n.tr("continuity.timeline"); subtitle:I18n.tr("continuity.timeline.detail") }
                            Repeater {
                                model: root.timeline
                                Surface {
                                    width:parent.width
                                    height:timelineItem.implicitHeight+28
                                    surfaceColor:"#351A2230"
                                    ColumnLayout {
                                        id:timelineItem
                                        anchors.fill:parent
                                        anchors.margins:14
                                        spacing:5
                                        Text { Layout.fillWidth:true; text:modelData.title || ""; color:Theme.accent; font.family:Theme.font; font.pixelSize:13; font.weight:Font.DemiBold }
                                        Text { Layout.fillWidth:true; text:(modelData.occurred_at || "").slice(0,10); color:Theme.textFaint; font.family:Theme.font; font.pixelSize:10 }
                                        Text { Layout.fillWidth:true; text:modelData.content || ""; color:Theme.text; font.family:Theme.font; font.pixelSize:12; wrapMode:Text.Wrap; textFormat:Text.PlainText }
                                    }
                                }
                            }
                            Text { width:parent.width; visible:root.timeline.length===0; text:I18n.tr("continuity.timeline.empty"); color:Theme.textMuted; font.family:Theme.font; font.pixelSize:13; horizontalAlignment:Text.AlignHCenter }
                        }
                    }

                    ScrollView {
                        clip: true
                        Column {
                            width: pages.width - 44
                            spacing: 14
                            SectionTitle { width:parent.width; title:I18n.tr("continuity.workspaces"); subtitle:I18n.tr("continuity.workspaces.detail") }
                            Surface {
                                width:parent.width
                                height:workspaceForm.implicitHeight+30
                                surfaceColor:"#461A2230"
                                ColumnLayout {
                                    id:workspaceForm
                                    anchors.fill:parent
                                    anchors.margins:15
                                    spacing:9
                                    TextField { id:profileName; Layout.fillWidth:true; placeholderText:I18n.tr("continuity.workspace.name") }
                                    RowLayout {
                                        Layout.fillWidth:true
                                        TextField { id:profileRoot; Layout.fillWidth:true; placeholderText:I18n.tr("continuity.workspace.root") }
                                        PrimaryButton { text:I18n.tr("common.browse"); subtle:true; onClicked:{ const chosen=bridge.continuity.chooseWorkspaceDirectory(); if(chosen) profileRoot.text=chosen } }
                                    }
                                    TextArea { id:profileDescription; Layout.fillWidth:true; Layout.preferredHeight:70; placeholderText:I18n.tr("continuity.workspace.description"); wrapMode:TextEdit.Wrap }
                                    RowLayout {
                                        Layout.fillWidth:true
                                        ComboBox { id:profileCli; Layout.fillWidth:true; textRole:"label"; valueRole:"value"; model:root.cliOptions; onActivated:{ profileAuth.currentIndex=0; profilePermission.currentIndex=0 } }
                                        ComboBox { id:profileAuth; Layout.fillWidth:true; model:root.selectedCliDefinition().auth_modes || [] }
                                        ComboBox { id:profilePermission; Layout.fillWidth:true; model:root.selectedCliDefinition().permission_modes || [] }
                                        ComboBox { id:profileExecution; Layout.fillWidth:true; textRole:"label"; valueRole:"value"; model:root.executionProfileOptions }
                                    }
                                    RowLayout {
                                        Layout.alignment:Qt.AlignRight
                                        PrimaryButton { visible:root.editingProfileId.length>0; text:I18n.tr("common.cancel"); subtle:true; onClicked:root.clearProfileEditor() }
                                        PrimaryButton { text:root.editingProfileId.length>0?I18n.tr("continuity.workspace.update"):I18n.tr("continuity.workspace.add"); enabled:profileName.text.trim().length>0 && profileRoot.text.trim().length>0; onClicked:{ const values={"name":profileName.text,"workspace_root":profileRoot.text,"description":profileDescription.text,"cli_id":profileCli.currentValue || "lumina_cli","auth_mode":profileAuth.currentText || "api","permission_mode":profilePermission.currentText || "plan","execution_profile_id":profileExecution.currentValue || ""}; if(root.editingProfileId.length>0) bridge.continuity.updateWorkspaceProfile(root.editingProfileId,values); else bridge.continuity.createWorkspaceProfile(values); root.clearProfileEditor() } }
                                    }
                                }
                            }
                            Repeater {
                                model: root.profiles
                                Surface {
                                    width:parent.width
                                    height:profileItem.implicitHeight+28
                                    surfaceColor:modelData.active?"#40243A38":"#351A2230"
                                    RowLayout {
                                        id:profileItem
                                        anchors.fill:parent
                                        anchors.margins:14
                                        spacing:12
                                        ColumnLayout {
                                            Layout.fillWidth:true
                                            spacing:4
                                            Text { Layout.fillWidth:true; text:(modelData.name || "") + (modelData.active ? " · " + I18n.tr("continuity.workspace.active") : ""); color:modelData.active?Theme.mint:Theme.text; font.family:Theme.font; font.pixelSize:14; font.weight:Font.DemiBold }
                                            Text { Layout.fillWidth:true; text:modelData.workspace_root || ""; color:Theme.textMuted; font.family:Theme.monoFont; font.pixelSize:11; elide:Text.ElideMiddle }
                                            Text { Layout.fillWidth:true; visible:(modelData.description || "").length>0; text:modelData.description || ""; color:Theme.textFaint; font.family:Theme.font; font.pixelSize:11; wrapMode:Text.Wrap }
                                            Text { Layout.fillWidth:true; text:(modelData.cli_id || "") + " · " + (modelData.auth_mode || "") + " · " + (modelData.permission_mode || "") + " · " + ((modelData.execution_profile_id || "") || I18n.tr("continuity.workspace.execution.account")); color:Theme.accent; font.family:Theme.monoFont; font.pixelSize:10; elide:Text.ElideRight }
                                            Repeater {
                                                model:modelData.recent_tasks || []
                                                Text { Layout.fillWidth:true; text:"• " + (modelData.goal || "") + " · " + (modelData.status || ""); color:Theme.textMuted; font.family:Theme.font; font.pixelSize:10; elide:Text.ElideRight }
                                            }
                                        }
                                        PrimaryButton { visible:!modelData.archived; text:I18n.tr("continuity.workspace.edit"); subtle:true; onClicked:root.editProfile(modelData) }
                                        PrimaryButton { visible:!modelData.active && !modelData.archived; text:I18n.tr("continuity.workspace.activate"); onClicked:bridge.continuity.activateWorkspaceProfile(modelData.profile_id) }
                                        PrimaryButton { visible:!modelData.archived; text:I18n.tr("continuity.archive"); subtle:true; danger:true; onClicked:bridge.continuity.archiveWorkspaceProfile(modelData.profile_id) }
                                    }
                                }
                            }
                        }
                    }

                    ScrollView {
                        clip: true
                        Column {
                            width: pages.width - 44
                            spacing: 16
                            SectionTitle { width:parent.width; title:I18n.tr("continuity.data"); subtitle:I18n.tr("continuity.data.detail") }
                            Surface {
                                width:parent.width
                                height:backupContent.implicitHeight+32
                                surfaceColor:"#461A2230"
                                ColumnLayout {
                                    id:backupContent
                                    anchors.fill:parent
                                    anchors.margins:16
                                    spacing:10
                                    Text { Layout.fillWidth:true; text:I18n.tr("continuity.backup.title"); color:Theme.text; font.family:Theme.font; font.pixelSize:15; font.weight:Font.DemiBold }
                                    Text { Layout.fillWidth:true; text:I18n.tr("continuity.backup.detail"); color:Theme.textMuted; font.family:Theme.font; font.pixelSize:12; wrapMode:Text.Wrap }
                                    CheckBox { id:includeCredentials; text:I18n.tr("continuity.backup.credentials"); checked:false }
                                    Text { Layout.fillWidth:true; visible:includeCredentials.checked; text:I18n.tr("continuity.backup.credentials.warning"); color:Theme.warning; font.family:Theme.font; font.pixelSize:11; wrapMode:Text.Wrap }
                                    PrimaryButton { Layout.alignment:Qt.AlignRight; text:I18n.tr("continuity.backup.action"); glyph:"\uE74E"; enabled:!bridge.continuity.busy; onClicked:bridge.continuity.createDataBackup(includeCredentials.checked) }
                                }
                            }
                            Surface {
                                width:parent.width
                                height:restoreContent.implicitHeight+32
                                surfaceColor:"#461A2230"
                                ColumnLayout {
                                    id:restoreContent
                                    anchors.fill:parent
                                    anchors.margins:16
                                    spacing:10
                                    Text { Layout.fillWidth:true; text:I18n.tr("continuity.restore.title"); color:Theme.text; font.family:Theme.font; font.pixelSize:15; font.weight:Font.DemiBold }
                                    Text { Layout.fillWidth:true; text:I18n.tr("continuity.restore.detail"); color:Theme.textMuted; font.family:Theme.font; font.pixelSize:12; wrapMode:Text.Wrap }
                                    PrimaryButton { Layout.alignment:Qt.AlignRight; text:I18n.tr("continuity.restore.choose_action"); subtle:true; enabled:!bridge.continuity.busy; onClicked:bridge.continuity.chooseRestoreBackup() }
                                }
                            }
                        }
                    }

                    ScrollView {
                        clip: true
                        Column {
                            width: pages.width - 44
                            spacing: 14
                            SectionTitle { width:parent.width; title:I18n.tr("continuity.preferences"); subtitle:I18n.tr("continuity.preferences.detail") }
                            Switch { id:proactiveEnabled; text:I18n.tr("continuity.proactive.enabled"); checked:!!root.settings.proactive_enabled }
                            Switch { id:desktopNotifications; text:I18n.tr("continuity.notifications.enabled"); checked:root.settings.desktop_notifications === undefined ? true : !!root.settings.desktop_notifications }
                            Switch { id:proactiveTts; text:I18n.tr("continuity.tts.enabled"); checked:!!root.settings.proactive_tts }
                            Switch { id:weeklyReviewEnabled; text:I18n.tr("continuity.weekly.enabled"); checked:root.settings.weekly_review_enabled === undefined ? true : !!root.settings.weekly_review_enabled }
                            RowLayout {
                                width:parent.width
                                Switch { id:morningEnabled; text:I18n.tr("continuity.morning.enabled"); checked:!!root.settings.morning_enabled }
                                TextField { id:morningTime; Layout.fillWidth:true; text:root.settings.morning_time || "09:00"; placeholderText:I18n.tr("continuity.morning.time") }
                                Switch { id:eveningEnabled; text:I18n.tr("continuity.evening.enabled"); checked:!!root.settings.evening_enabled }
                                TextField { id:eveningTime; Layout.fillWidth:true; text:root.settings.evening_time || "20:30"; placeholderText:I18n.tr("continuity.evening.time") }
                            }
                            RowLayout {
                                width:parent.width
                                TextField { id:quietStart; Layout.fillWidth:true; text:root.settings.quiet_start || "22:00"; placeholderText:I18n.tr("continuity.quiet.start") }
                                TextField { id:quietEnd; Layout.fillWidth:true; text:root.settings.quiet_end || "08:00"; placeholderText:I18n.tr("continuity.quiet.end") }
                            }
                            RowLayout {
                                width:parent.width
                                Label { text:I18n.tr("continuity.daily.max"); color:Theme.textMuted; font.family:Theme.font }
                                SpinBox { id:dailyMax; from:0; to:12; value:root.settings.max_proactive_per_day === undefined ? 2 : root.settings.max_proactive_per_day }
                                Label { text:I18n.tr("continuity.checkin.hours"); color:Theme.textMuted; font.family:Theme.font }
                                SpinBox { id:checkinHours; from:1; to:720; value:root.settings.check_in_after_hours || 24 }
                                Label { text:I18n.tr("continuity.welcome.hours"); color:Theme.textMuted; font.family:Theme.font }
                                SpinBox { id:welcomeHours; from:1; to:2160; value:root.settings.welcome_back_after_hours || 8 }
                            }
                            RowLayout {
                                width:parent.width
                                Label { text:I18n.tr("continuity.weekly.day"); color:Theme.textMuted; font.family:Theme.font }
                                SpinBox { id:weeklyDay; from:0; to:6; value:root.settings.weekly_review_day === undefined ? 6 : root.settings.weekly_review_day }
                                Label { text:I18n.tr("continuity.weekly.hour"); color:Theme.textMuted; font.family:Theme.font }
                                SpinBox { id:weeklyHour; from:0; to:23; value:root.settings.weekly_review_hour === undefined ? 18 : root.settings.weekly_review_hour }
                            }
                            PrimaryButton {
                                text:I18n.tr("common.save")
                                Layout.alignment:Qt.AlignRight
                                enabled:!bridge.continuity.busy
                                onClicked:bridge.continuity.updateSettings({
                                    "proactive_enabled":proactiveEnabled.checked,
                                    "desktop_notifications":desktopNotifications.checked,
                                    "proactive_tts":proactiveTts.checked,
                                    "weekly_review_enabled":weeklyReviewEnabled.checked,
                                    "morning_enabled":morningEnabled.checked,
                                    "morning_time":morningTime.text,
                                    "evening_enabled":eveningEnabled.checked,
                                    "evening_time":eveningTime.text,
                                    "quiet_start":quietStart.text,
                                    "quiet_end":quietEnd.text,
                                    "max_proactive_per_day":dailyMax.value,
                                    "check_in_after_hours":checkinHours.value,
                                    "welcome_back_after_hours":welcomeHours.value,
                                    "weekly_review_day":weeklyDay.value,
                                    "weekly_review_hour":weeklyHour.value
                                })
                            }
                        }
                    }
                }
            }
        }
    ]
}
