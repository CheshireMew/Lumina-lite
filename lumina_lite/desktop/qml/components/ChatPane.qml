import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme

Surface {
    id: root
    elevated: true
    signal requestHistory()
    signal requestConnections()
    clip: true

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        Item {
            Layout.fillWidth: true
            Layout.preferredHeight: 74
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 22
                anchors.rightMargin: 16
                spacing: 12
                Column {
                    Layout.fillWidth: true
                    spacing: 3
                    Text {
                        text: bridge.conversation.conversationTitle
                        color: Theme.text
                        font.family: Theme.font
                        font.pixelSize: 16
                        font.weight: Font.DemiBold
                    }
                    Text {
                        text: bridge.conversation.conversationSubtitle
                        color: Theme.textMuted
                        font.family: Theme.font
                        font.pixelSize: 11
                    }
                }
                Pill {
                    visible: bridge.conversation.statusKind !== "idle"
                    text: bridge.conversation.statusText
                    accentColor: Theme.statusColor(bridge.conversation.statusKind)
                }
                IconButton {
                    glyph: "\uE81C"
                    label: I18n.tr("history.button")
                    buttonSize: 40
                    onClicked: root.requestHistory()
                }
            }
            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                height: 1
                color: Theme.border
            }
        }

        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true

            ListView {
                id: messageList
                objectName: "messageList"
                property bool autoFollow: true
                anchors.fill: parent
                anchors.leftMargin: 20
                anchors.rightMargin: 14
                anchors.topMargin: 12
                anchors.bottomMargin: 10
                spacing: 6
                clip: true
                model: bridge.conversation.messages
                delegate: ChatBubble {
                    width: messageList.width - 8
                    message: modelData
                }
                ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }
                footer: Item { width: 1; height: 8 }
                onMovementStarted: autoFollow = false
                onMovementEnded: autoFollow = atYEnd
                onCountChanged: {
                    if (autoFollow)
                        Qt.callLater(positionViewAtEnd)
                }
                onContentHeightChanged: {
                    if (autoFollow)
                        Qt.callLater(positionViewAtEnd)
                }
            }

            PrimaryButton {
                objectName: "loadEarlierHistoryButton"
                visible: bridge.conversation.hasEarlierHistory
                anchors.horizontalCenter: parent.horizontalCenter
                anchors.top: parent.top
                anchors.topMargin: 8
                text: I18n.tr(
                    bridge.conversation.viewingHistory
                        ? "history.load_earlier_date"
                        : "history.load_earlier"
                )
                subtle: true
                implicitHeight: 34
                onClicked: bridge.conversation.loadEarlierHistory()
            }

            PrimaryButton {
                visible: bridge.conversation.viewingHistory
                anchors.horizontalCenter: parent.horizontalCenter
                anchors.bottom: parent.bottom
                anchors.bottomMargin: 8
                text: I18n.tr("history.return_latest")
                subtle: true
                implicitHeight: 34
                onClicked: {
                    messageList.autoFollow = true
                    bridge.conversation.showLatestHistory()
                }
            }
        }

        ColumnLayout {
            id: activeAgentTaskList
            objectName: "agentTaskCard"
            visible: bridge.agent.activeAgentTasks.length > 0
            Layout.fillWidth: true
            Layout.preferredHeight: visible
                                    ? activeTaskRepeater.count * 68
                                      + Math.max(0, activeTaskRepeater.count - 1) * spacing
                                    : 0
            spacing: 6

            Repeater {
                id: activeTaskRepeater
                objectName: "activeTaskRepeater"
                model: bridge.agent.activeAgentTasks
                delegate: Rectangle {
                    required property var modelData
                    objectName: "activeAgentTaskCard"
                    Layout.fillWidth: true
                    Layout.preferredHeight: 68
                    color: "#B5141925"
                    border.width: 1
                    border.color: "#38A99AF8"

                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: 18
                        anchors.rightMargin: 14
                        spacing: 12

                        Rectangle {
                            Layout.preferredWidth: 34
                            Layout.preferredHeight: 34
                            radius: 12
                            color: "#20A99AF8"
                            Text {
                                anchors.centerIn: parent
                                text: "\uE945"
                                color: Theme.lavender
                                font.family: Theme.iconFont
                                font.pixelSize: 16
                            }
                        }

                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: 3
                            Text {
                                Layout.fillWidth: true
                                text: modelData.goal || I18n.tr("main.agent_task.title")
                                color: Theme.text
                                elide: Text.ElideRight
                                font.family: Theme.font
                                font.pixelSize: 13
                                font.weight: Font.DemiBold
                            }
                            Text {
                                Layout.fillWidth: true
                                text: (modelData.status_label || "")
                                      + " · " + (modelData.stage_label || "")
                                      + " · " + (modelData.elapsed_text || "0:00")
                                color: modelData.status === "waiting_permission"
                                       ? Theme.warning : Theme.textMuted
                                elide: Text.ElideRight
                                font.family: Theme.font
                                font.pixelSize: 11
                            }
                        }

                        IconButton {
                            objectName: "showActiveAgentTaskDetailButton"
                            property string taskId: modelData.task_id || ""
                            glyph: "\uE946"
                            label: I18n.tr("main.agent_task.details")
                            onClicked: bridge.agent.showAgentTaskDetail(taskId)
                        }

                        IconButton {
                            objectName: "cancelAgentTaskButton"
                            property string taskId: modelData.task_id || ""
                            visible: Boolean(modelData.can_cancel)
                            glyph: "\uE71A"
                            label: I18n.tr("main.agent_task.cancel")
                            accentColor: Theme.danger
                            onClicked: bridge.agent.cancelAgentTask(taskId)
                        }
                    }
                }
            }
        }

        Rectangle {
            id: agentTaskDetailCard
            property var detail: bridge.agent.selectedAgentTaskDetail
            property var workbench: detail.workbench || ({})
            visible: Boolean(detail && detail.task_id)
            Layout.fillWidth: true
            Layout.preferredHeight: visible ? (detail.can_revise ? 520 : 460) : 0
            color: "#E5121722"
            border.width: 1
            border.color: "#48A99AF8"

            ColumnLayout {
                anchors.fill: parent
                anchors.margins: 14
                spacing: 8

                RowLayout {
                    Layout.fillWidth: true
                    Text {
                        Layout.fillWidth: true
                        text: I18n.tr("main.agent_task.details")
                        color: Theme.text
                        font.family: Theme.font
                        font.pixelSize: 13
                        font.weight: Font.DemiBold
                    }
                    IconButton {
                        glyph: "\uE711"
                        label: I18n.tr("main.agent_task.details_close")
                        onClicked: bridge.agent.closeAgentTaskDetail()
                    }
                }

                ScrollView {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    clip: true
                    Column {
                        width: parent.width - 14
                        spacing: 9
                        TextArea {
                            width: parent.width
                            height: Math.max(96, Math.min(190, contentHeight + 20))
                            readOnly: true
                            selectByMouse: true
                            wrapMode: TextEdit.Wrap
                            text: agentTaskDetailCard.detail.detail_text || ""
                            color: Theme.textMuted
                            font.family: Theme.font
                            font.pixelSize: 11
                            background: null
                        }
                        Text {
                            visible: (agentTaskDetailCard.workbench.artifacts || []).length > 0
                            text: I18n.tr("main.agent_task.workbench.artifacts")
                            color: Theme.text
                            font.family: Theme.font
                            font.pixelSize: 12
                            font.weight: Font.DemiBold
                        }
                        Repeater {
                            model: agentTaskDetailCard.workbench.artifacts || []
                            RowLayout {
                                width: parent.width
                                spacing: 8
                                Pill { text:modelData.change_label || ""; accentColor:modelData.change === "deleted" ? Theme.danger : Theme.mint }
                                Text { Layout.fillWidth:true; text:modelData.relative_path || ""; color:Theme.textMuted; font.family:Theme.monoFont; font.pixelSize:10; elide:Text.ElideMiddle }
                                PrimaryButton { visible:!!modelData.can_open; text:I18n.tr("main.agent_task.workbench.open"); subtle:true; onClicked:bridge.system.openWorkspaceItem(modelData.relative_path || "") }
                                PrimaryButton { visible:!!modelData.can_reveal; text:I18n.tr("main.agent_task.workbench.reveal"); subtle:true; onClicked:bridge.system.revealWorkspaceItem(modelData.relative_path || "") }
                            }
                        }
                        Text {
                            visible: (agentTaskDetailCard.workbench.verification || []).length > 0
                            text: I18n.tr("main.agent_task.workbench.verification")
                            color: Theme.text
                            font.family: Theme.font
                            font.pixelSize: 12
                            font.weight: Font.DemiBold
                        }
                        Repeater {
                            model: agentTaskDetailCard.workbench.verification || []
                            RowLayout {
                                width: parent.width
                                Text { text:modelData.passed ? "✓" : "!"; color:modelData.passed?Theme.mint:Theme.danger; font.pixelSize:13 }
                                Text { Layout.fillWidth:true; text:modelData.label || modelData.command || modelData.name || JSON.stringify(modelData); color:Theme.textMuted; font.family:Theme.monoFont; font.pixelSize:10; wrapMode:Text.Wrap }
                            }
                        }
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    visible: Boolean(agentTaskDetailCard.detail.can_revise)
                    TextField {
                        id: taskRevisionInput
                        Layout.fillWidth: true
                        placeholderText: I18n.tr(
                            "main.agent_task.details_revision_placeholder"
                        )
                        color: Theme.text
                    }
                    PrimaryButton {
                        text: I18n.tr(
                            "main.agent_task.details_revision_submit"
                        )
                        enabled: taskRevisionInput.text.trim().length > 0
                        onClicked: {
                            if (bridge.agent.reviseAgentTask(
                                        agentTaskDetailCard.detail.task_id || "",
                                        taskRevisionInput.text.trim())) {
                                taskRevisionInput.clear()
                            }
                        }
                    }
                }
            }
        }

        Rectangle {
            id: taskHistoryCard
            visible: bridge.agent.agentTaskHistory.length > 0
                     || bridge.agent.agentTaskHistoryLoading
            Layout.fillWidth: true
            Layout.preferredHeight: visible ? 34 + bridge.agent.agentTaskHistory.length * 48 : 0
            color: "#7A141925"
            border.width: 1
            border.color: Theme.border

            ColumnLayout {
                anchors.fill: parent
                anchors.leftMargin: 16
                anchors.rightMargin: 12
                spacing: 0

                RowLayout {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 32
                    Text {
                        Layout.fillWidth: true
                        text: I18n.tr("main.agent_task.history")
                              + (bridge.agent.agentTaskHistoryLoading
                                 ? " · " + I18n.tr("common.loading")
                                 : "")
                        color: Theme.textMuted
                        font.family: Theme.font
                        font.pixelSize: 11
                        font.weight: Font.DemiBold
                    }
                    ToolButton {
                        enabled: !bridge.agent.agentTaskHistoryLoading
                                 && bridge.agent.agentTaskHistoryHasPrevious
                        text: "‹"
                        onClicked: bridge.agent.loadPreviousAgentTaskHistory()
                    }
                    Text {
                        text: bridge.agent.agentTaskHistoryPage
                        color: Theme.textFaint
                        font.family: Theme.font
                        font.pixelSize: 10
                    }
                    ToolButton {
                        enabled: !bridge.agent.agentTaskHistoryLoading
                                 && bridge.agent.agentTaskHistoryHasNext
                        text: "›"
                        onClicked: bridge.agent.loadNextAgentTaskHistory()
                    }
                }

                Repeater {
                    model: bridge.agent.agentTaskHistory
                    delegate: RowLayout {
                        required property var modelData
                        Layout.fillWidth: true
                        Layout.preferredHeight: 48
                        spacing: 10
                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: 2
                            Text {
                                Layout.fillWidth: true
                                text: modelData.goal || I18n.tr("main.agent_task.title")
                                color: Theme.text
                                elide: Text.ElideRight
                                font.family: Theme.font
                                font.pixelSize: 12
                            }
                            Text {
                                Layout.fillWidth: true
                                text: (modelData.status_label || modelData.status || "")
                                      + " · "
                                      + (modelData.display_summary || "")
                                color: modelData.presentation_warning
                                       ? Theme.warning
                                       : (modelData.status === "failed" ? Theme.danger : Theme.textMuted)
                                elide: Text.ElideRight
                                font.family: Theme.font
                                font.pixelSize: 10
                            }
                        }
                        IconButton {
                            glyph: "\uE946"
                            label: I18n.tr("main.agent_task.details")
                            onClicked: bridge.agent.showAgentTaskDetail(
                                           modelData.task_id || "")
                        }
                        IconButton {
                            visible: modelData.status === "interrupted"
                            glyph: "\uE72C"
                            label: I18n.tr("main.agent_task.retry")
                            onClicked: bridge.agent.retryAgentTask(modelData.task_id || "")
                        }
                    }
                }
            }
        }

        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: composer.implicitHeight + 22
            color: "#9E121722"
            border.width: 1
            border.color: Theme.border

            RowLayout {
                id: composer
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                anchors.leftMargin: 16
                anchors.rightMargin: 14
                spacing: 8

                TextArea {
                    id: input
                    objectName: "messageComposer"
                    property int characterCount: bridge.conversation.messageCharacterCount(text)
                    property bool overCharacterLimit: characterCount > bridge.conversation.messageCharacterLimit
                    Accessible.name: I18n.tr("main.message_input")
                    Accessible.role: Accessible.EditableText
                    Accessible.description: overCharacterLimit
                                            ? I18n.trv(
                                                  "main.message_too_long",
                                                  {"limit": bridge.conversation.messageCharacterLimit}
                                              )
                                            : ""
                    Layout.fillWidth: true
                    Layout.minimumHeight: 46
                    Layout.maximumHeight: 112
                    enabled: bridge.conversation.chatAvailable
                    placeholderText: bridge.conversation.chatAvailable
                                     ? I18n.trv("main.input.placeholder", {"display_name": bridge.avatar.characterName})
                                     : bridge.conversation.chatUnavailableText
                    color: Theme.text
                    placeholderTextColor: Theme.textFaint
                    selectionColor: Theme.accent
                    selectedTextColor: Theme.bg0
                    wrapMode: TextArea.Wrap
                    onTextChanged: {
                        const bounded = bridge.conversation.boundMessageForComposer(text)
                        if (bounded !== text)
                            text = bounded
                    }
                    font.family: Theme.font
                    font.pixelSize: 14
                    leftPadding: 14
                    rightPadding: 14
                    topPadding: 12
                    bottomPadding: characterCounter.visible ? 24 : 10
                    background: Rectangle {
                        radius: 15
                        color: input.activeFocus ? "#18FFFFFF" : "#0DFFFFFF"
                        border.width: 1
                        border.color: input.activeFocus ? "#60E8799A" : Theme.border
                    }
                    Text {
                        id: characterCounter
                        objectName: "messageCharacterCounter"
                        anchors.right: parent.right
                        anchors.bottom: parent.bottom
                        anchors.rightMargin: 12
                        anchors.bottomMargin: 5
                        z: 2
                        visible: input.characterCount
                                 >= bridge.conversation.messageCharacterLimit * 0.8
                        text: input.characterCount + " / "
                              + bridge.conversation.messageCharacterLimit
                        color: input.overCharacterLimit
                               ? Theme.danger : Theme.textFaint
                        font.family: Theme.font
                        font.pixelSize: 10
                    }
                    Keys.onReturnPressed: event => {
                        if (event.modifiers & Qt.ShiftModifier) {
                            input.insert(input.cursorPosition, "\n")
                        } else if (bridge.conversation.sendMessage(input.text)) {
                            input.clear()
                        }
                        event.accepted = true
                    }
                }

                IconButton {
                    visible: !bridge.conversation.chatAvailable
                    glyph: "\uE968"
                    label: I18n.tr("main.ai_connections")
                    accentColor: Theme.mint
                    onClicked: root.requestConnections()
                }
                IconButton {
                    glyph: bridge.conversation.attachmentBusy ? "\uE711" : "\uE722"
                    label: bridge.conversation.attachmentBusy
                           ? (bridge.conversation.attachmentCancelling
                              ? I18n.tr("main.attach_cancelling")
                              : I18n.tr("main.attach_cancel"))
                           : I18n.tr("main.attach_files")
                    enabled: bridge.conversation.attachmentBusy
                             ? !bridge.conversation.attachmentCancelling
                             : (bridge.agent.agentMode && !bridge.conversation.turnRunning)
                    accentColor: bridge.conversation.attachmentBusy ? Theme.danger : Theme.accent
                    onClicked: {
                        if (bridge.conversation.attachmentBusy)
                            bridge.conversation.cancelAttachmentStaging()
                        else
                            bridge.conversation.attachFiles()
                    }
                }
                IconButton {
                    glyph: bridge.conversation.voiceActive ? "\uE765" : "\uE720"
                    label: I18n.tr("main.voice.input")
                    selected: bridge.conversation.voiceActive
                    accentColor: Theme.mint
                    onClicked: bridge.conversation.toggleVoice()
                }
                IconButton {
                    visible: bridge.conversation.speechActive
                    glyph: "\uE71A"
                    label: I18n.tr("main.stop_speech")
                    accentColor: Theme.danger
                    onClicked: bridge.conversation.stopSpeech()
                }
                IconButton {
                    visible: bridge.conversation.turnRunning
                    glyph: "\uE71A"
                    label: I18n.tr("main.interrupt")
                    accentColor: Theme.danger
                    onClicked: bridge.conversation.interruptTurn()
                }
                PrimaryButton {
                    objectName: "sendMessageButton"
                    visible: !bridge.conversation.turnRunning
                    glyph: "\uE724"
                    text: I18n.tr("main.send")
                    enabled: bridge.conversation.chatAvailable
                             && input.characterCount > 0
                             && !input.overCharacterLimit
                    implicitWidth: 82
                    onClicked: {
                        if (bridge.conversation.sendMessage(input.text)) input.clear()
                    }
                }
            }
        }
    }

    Connections {
        target: bridge.conversation
        function onComposerInsertRequested(text) {
            input.text = input.text.length ? input.text + "\n" + text : text
            input.forceActiveFocus()
        }
    }
}
