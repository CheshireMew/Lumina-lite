import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../components"

OverlayShell {
    id: root
    objectName: "connectionsView"
    title: bridge.tr("connections.title")
    subtitle: bridge.tr("connections.subtitle")
    glyph: "\uE968"
    property var snapshot: ({})
    property var items: []
    property var chatChoices: []
    property var executionChoices: []
    property var cliChoices: []
    property var authChoices: []
    property int selectedIndex: 0
    property string pendingInstallCli: ""
    property string routingChatProfileId: ""
    property string routingCliId: ""
    property string routingAuthMode: ""
    property string routingExecutionProfileId: ""
    property bool loadingRouting: true
    property bool loadingProfile: true
    property bool profileDirty: false
    property string storedApiKey: ""

    function findChoice(model, value) {
        for (let i = 0; i < model.length; ++i) if (model[i].value === value) return i
        return 0
    }

    function selectedCliInfo() {
        for (const cli of snapshot.clis || []) if (cli.cli_id === routingCliId) return cli
        return ({"name":"任务执行 CLI","installed":false,"install_available":false,"resolved_path":""})
    }

    function profileIsReadOnly() {
        return providerId.text === "pollinations" || providerId.text === "echo"
    }

    function cliStatusText() {
        const cli = selectedCliInfo()
        if (cli.installed) {
            if (cli.bundled) return cli.name + " · 内置可用"
            return cli.name + " · 已识别" + (cli.version ? " · " + cli.version : "")
        }
        return cli.name + " · 未检测到"
    }

    function applyRoutingSelections() {
        chatAssignment.currentIndex = findChoice(chatChoices, routingChatProfileId)
        executionCli.currentIndex = findChoice(cliChoices, routingCliId)
        authMode.currentIndex = findChoice(authChoices, routingAuthMode)
        executionAssignment.currentIndex = findChoice(executionChoices, routingExecutionProfileId)
    }

    function refreshExecutionOptions(preferredAuth, preferredProfile) {
        const cli = selectedCliInfo()
        const nextAuthChoices = []
        for (const mode of cli.auth_modes || [])
            nextAuthChoices.push({"label": mode === "account" ? "CLI 登录账号" : "API", "value": mode})
        const nextExecutionChoices = [{"label":"未选择","value":""}]
        for (const profile of snapshot.profiles || []) {
            if ((profile.supported_cli_ids || []).indexOf(routingCliId) >= 0)
                nextExecutionChoices.push({"label":profile.name,"value":profile.profile_id})
        }
        authChoices = nextAuthChoices
        executionChoices = nextExecutionChoices
        const authIndex = findChoice(authChoices, preferredAuth || routingAuthMode)
        const executionIndex = findChoice(executionChoices, preferredProfile || routingExecutionProfileId)
        routingAuthMode = authChoices.length ? authChoices[authIndex].value : ""
        routingExecutionProfileId = executionChoices.length ? executionChoices[executionIndex].value : ""
        Qt.callLater(applyRoutingSelections)
    }

    function rebuildRoutingCatalog() {
        const nextChatChoices = []
        for (const item of snapshot.definitions || []) {
            if (item.provider_id === "pollinations" || item.provider_id === "echo")
                nextChatChoices.push({"label": item.name, "value": item.profile_id})
        }
        for (const profile of snapshot.profiles || []) {
            if (profile.chat_supported)
                nextChatChoices.push({"label": profile.name, "value": profile.profile_id})
        }
        const nextCliChoices = []
        for (const cli of snapshot.clis || [])
            nextCliChoices.push({"label":cli.name,"value":cli.cli_id,"installed":cli.installed})
        chatChoices = nextChatChoices
        cliChoices = nextCliChoices
    }

    function load(selectId) {
        loadingRouting = true
        snapshot = bridge.providerSnapshot()
        routingChatProfileId = snapshot.chatProfileId || ""
        routingCliId = snapshot.cliId || "lumina_agent"
        routingAuthMode = snapshot.authMode || "api"
        routingExecutionProfileId = snapshot.executionProfileId || ""
        items = snapshot.connectionItems || []
        rebuildRoutingCatalog()
        refreshExecutionOptions(routingAuthMode, routingExecutionProfileId)
        Qt.callLater(applyRoutingSelections)
        let target = 0
        const preferredId = selectId || routingChatProfileId || routingExecutionProfileId
        if (preferredId) for (let i = 0; i < items.length; ++i) if (items[i].profile_id === preferredId) target = i
        selectedIndex = target
        profileList.currentIndex = target
        setFields(items[target] || {})
        Qt.callLater(function() { root.loadingRouting = false })
    }

    function setFields(item) {
        loadingProfile = true
        profileId.text = item.profile_id || ""
        providerId.text = item.provider_id || "custom"
        profileName.text = item.name || ""
        storedApiKey = item.api_key || ""
        apiKey.text = bridge.maskSecret(storedApiKey)
        chatEndpoint.text = item.chat_endpoint || ""
        chatModel.text = item.chat_model || ""
        contextTokens.text = String(item.context_window_tokens || 16384)
        outputTokens.text = String(item.max_output_tokens || 2048)
        openaiBase.text = item.openai_base_url || ""
        anthropicBase.text = item.anthropic_base_url || ""
        executionModel.text = item.execution_model || ""
        heavyModel.text = item.heavy_model || ""
        balancedModel.text = item.balanced_model || ""
        lightModel.text = item.light_model || ""
        subagentModel.text = item.subagent_model || ""
        effortLevel.text = item.effort_level || ""
        profileDirty = false
        Qt.callLater(function() { root.loadingProfile = false })
    }

    function saveRouting() {
        if (loadingRouting)
            return false
        const supportedPermissions = selectedCliInfo().permission_modes || ["plan"]
        let permission = snapshot.permissionMode || "plan"
        if (supportedPermissions.indexOf(permission) < 0)
            permission = supportedPermissions[0]
        if (!bridge.saveSettings({"agent":{"cli_id":routingCliId,"auth_mode":routingAuthMode,"permission_mode":permission}}))
            return false
        return bridge.saveModelBindings(routingChatProfileId, routingAuthMode === "api" ? routingExecutionProfileId : "")
    }

    function scheduleProfileSave() {
        if (loadingProfile || providerId.text === "pollinations" || providerId.text === "echo")
            return
        profileDirty = true
        profileSaveTimer.restart()
    }

    function persistProfile() {
        if (loadingProfile || !profileDirty)
            return true
        if (!profileName.text.trim())
            return false
        const savedId = bridge.saveProvider(profileMap())
        if (!savedId)
            return false
        loadingProfile = true
        profileId.text = savedId
        profileDirty = false
        if (!apiKey.field.activeFocus)
            apiKey.text = bridge.maskSecret(storedApiKey)
        snapshot = bridge.providerSnapshot()
        items = snapshot.connectionItems || []
        if (!routingExecutionProfileId && snapshot.executionProfileId)
            routingExecutionProfileId = snapshot.executionProfileId
        rebuildRoutingCatalog()
        refreshExecutionOptions(routingAuthMode, routingExecutionProfileId)
        Qt.callLater(function() { root.loadingProfile = false })
        return true
    }

    function profileMap() {
        return {
            "profile_id": profileId.text,
            "provider_id": providerId.text || "custom",
            "name": profileName.text.trim(),
            "api_key": storedApiKey.trim(),
            "chat_endpoint": chatEndpoint.text.trim(),
            "chat_model": chatModel.text.trim(),
            "context_window_tokens": parseInt(contextTokens.text),
            "max_output_tokens": parseInt(outputTokens.text),
            "openai_base_url": openaiBase.text.trim(),
            "anthropic_base_url": anthropicBase.text.trim(),
            "execution_model": executionModel.text.trim(),
            "heavy_model": heavyModel.text.trim(),
            "balanced_model": balancedModel.text.trim(),
            "light_model": lightModel.text.trim(),
            "subagent_model": subagentModel.text.trim(),
            "effort_level": effortLevel.text.trim()
        }
    }

    Timer { id: profileSaveTimer; interval: 650; repeat: false; onTriggered: root.persistProfile() }
    Component.onCompleted: load("")
    Component.onDestruction: root.persistProfile()
    onCloseRequested: root.persistProfile()

    contentItem: [
        Dialog {
            id: installDialog
            parent: Overlay.overlay
            anchors.centerIn: parent
            modal: true
            title: "安装任务执行 CLI"
            standardButtons: Dialog.Ok | Dialog.Cancel
            onAccepted: bridge.installCli(root.pendingInstallCli)
            contentItem: Text {
                text: "没有检测到 " + (root.selectedCliInfo().name || "所选 CLI") + "。\nLumina 将使用官方 npm 包进行安装，完成后会自动重新检测。"
                color: Theme.text
                font.family: Theme.font
                font.pixelSize: 13
                wrapMode: Text.Wrap
                width: 380
            }
        },
        ColumnLayout {
            anchors.fill: parent
            anchors.margins: 18
            spacing: 16

            Surface {
                Layout.fillWidth: true
                Layout.preferredHeight: 190
                surfaceColor: "#701B202D"
                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 16
                    spacing: 10
                    SectionTitle {
                        Layout.fillWidth: true
                        title: "当前模型分工"
                        subtitle: "在这里决定聊天和任务执行使用什么；下方连接库只负责提供可复用的 API 配置。"
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 12
                        LabeledCombo {
                            id: chatAssignment
                            objectName: "chatAssignmentCombo"
                            Layout.fillWidth: true
                            Layout.preferredWidth: 240
                            label: "聊天连接 / 模型"
                            model: root.chatChoices
                            combo.textRole: "label"
                            combo.valueRole: "value"
                            combo.onActivated: {
                                root.routingChatProfileId = currentValue
                                root.saveRouting()
                            }
                        }
                        LabeledCombo {
                            id: executionCli
                            objectName: "executionCliCombo"
                            Layout.fillWidth: true
                            Layout.preferredWidth: 220
                            label: "任务执行 CLI"
                            model: root.cliChoices
                            combo.textRole: "label"
                            combo.valueRole: "value"
                            combo.onActivated: {
                                root.routingCliId = currentValue
                                root.refreshExecutionOptions("", "")
                                Qt.callLater(root.saveRouting)
                            }
                        }
                        LabeledCombo {
                            id: authMode
                            objectName: "executionAuthCombo"
                            Layout.fillWidth: true
                            Layout.preferredWidth: 220
                            label: "执行凭据"
                            model: root.authChoices
                            combo.textRole: "label"
                            combo.valueRole: "value"
                            combo.onActivated: {
                                root.routingAuthMode = currentValue
                                root.saveRouting()
                            }
                        }
                        LabeledCombo {
                            id: executionAssignment
                            objectName: "executionProfileCombo"
                            Layout.fillWidth: true
                            Layout.preferredWidth: 260
                            label: "执行 API 连接 / 模型"
                            model: root.executionChoices
                            combo.textRole: "label"
                            combo.valueRole: "value"
                            visible: root.routingAuthMode === "api"
                            combo.onActivated: {
                                root.routingExecutionProfileId = currentValue
                                root.saveRouting()
                            }
                        }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 10
                        Text {
                            objectName: "executionCliStatus"
                            Layout.fillWidth: true
                            text: root.cliStatusText()
                            color: root.selectedCliInfo().installed ? Theme.accent : Theme.warning
                            font.family: Theme.font
                            font.pixelSize: 12
                            elide: Text.ElideMiddle
                        }
                        PrimaryButton { text: "重新扫描 CLI"; subtle: true; onClicked: { root.persistProfile(); root.load("") } }
                        PrimaryButton {
                            text: "安装 CLI"
                            subtle: true
                            visible: !root.selectedCliInfo().installed && root.selectedCliInfo().install_available
                            onClicked: {
                                root.persistProfile()
                                root.pendingInstallCli = root.routingCliId
                                installDialog.open()
                            }
                        }
                    }
                }
            }

            RowLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                spacing: 16

            Surface {
                Layout.preferredWidth: 248
                Layout.fillHeight: true
                surfaceColor: "#80111620"
                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 10
                    spacing: 8
                    Text { text: bridge.tr("connections.profiles"); color: Theme.textMuted; font.family: Theme.font; font.pixelSize: 11; font.weight: Font.DemiBold; Layout.leftMargin: 8; Layout.topMargin: 6 }
                    ListView {
                        id: profileList
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        spacing: 4
                        model: root.items
                        delegate: Button {
                            width: profileList.width
                            height: 54
                            hoverEnabled: true
                            contentItem: Column {
                                leftPadding: 10
                                anchors.verticalCenter: parent.verticalCenter
                                Text { text: modelData.name || bridge.tr("connections.unnamed_connection"); color: index === root.selectedIndex ? Theme.text : Theme.textMuted; font.family: Theme.font; font.pixelSize: 13; font.weight: index === root.selectedIndex ? Font.DemiBold : Font.Normal; elide: Text.ElideRight; width: parent.width - 14 }
                                Text { text: modelData.api_key ? "已配置" : "服务商预设"; color: index === root.selectedIndex ? Theme.accent : Theme.textFaint; font.family: Theme.font; font.pixelSize: 10 }
                            }
                            background: Rectangle { radius: 12; color: index === root.selectedIndex ? "#20E8799A" : (parent.hovered ? "#0FFFFFFF" : "transparent"); border.width: index === root.selectedIndex ? 1 : 0; border.color: "#35E8799A" }
                            onClicked: { root.persistProfile(); root.selectedIndex = index; profileList.currentIndex = index; root.setFields(modelData) }
                        }
                    }
                    PrimaryButton {
                        Layout.fillWidth: true
                        text: bridge.tr("connections.new_connection")
                        glyph: "\uE710"
                        subtle: true
                        onClicked: {
                            root.persistProfile()
                            root.setFields({"provider_id":"custom","name":bridge.tr("connections.unnamed_connection")})
                            profileId.text = ""
                        }
                    }
                }
            }

            Surface {
                Layout.fillWidth: true
                Layout.fillHeight: true
                surfaceColor: "#65111620"

                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 18
                    spacing: 12

                    ScrollView {
                        id: editorScroll
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        Column {
                            width: editorScroll.availableWidth
                            spacing: 14
                            TextField { id: profileId; visible: false }
                            TextField { id: providerId; visible: false }
                            TextField { id: chatEndpoint; visible: false; onTextChanged: root.scheduleProfileSave() }
                            TextField { id: openaiBase; visible: false; onTextChanged: root.scheduleProfileSave() }
                            TextField { id: anthropicBase; visible: false; onTextChanged: root.scheduleProfileSave() }
                            TextField { id: contextTokens; visible: false }
                            TextField { id: outputTokens; visible: false }
                            TextField { id: heavyModel; visible: false }
                            TextField { id: balancedModel; visible: false }
                            TextField { id: lightModel; visible: false }
                            TextField { id: subagentModel; visible: false }
                            TextField { id: effortLevel; visible: false }
                            SectionTitle { width: parent.width; title: "模型服务商"; subtitle: "选择预设后只需要填写 API Key；地址和 CLI 参数由 Lumina 管理。" }
                            LabeledField { id: profileName; width: parent.width; label: "连接名称"; readOnly: root.profileIsReadOnly(); field.onTextChanged: root.scheduleProfileSave() }
                            LabeledField {
                                id: apiKey
                                objectName: "apiKeyField"
                                width: parent.width
                                label: bridge.tr("connections.api_key")
                                echoMode: field.activeFocus ? TextInput.Password : TextInput.Normal
                                visible: providerId.text !== "pollinations" && providerId.text !== "echo"
                                field.onActiveFocusChanged: {
                                    if (field.activeFocus) {
                                        apiKey.text = root.storedApiKey
                                        field.selectAll()
                                    } else {
                                        apiKey.text = bridge.maskSecret(root.storedApiKey)
                                    }
                                }
                                field.onTextEdited: {
                                    root.storedApiKey = text
                                    root.scheduleProfileSave()
                                }
                            }
                            Row {
                                width: parent.width; spacing: 12
                                LabeledField { id: chatModel; width:(parent.width-12)/2; label:"聊天模型"; visible: chatEndpoint.text.length > 0; readOnly: root.profileIsReadOnly(); field.onTextChanged: root.scheduleProfileSave() }
                                LabeledField { id: executionModel; width:(parent.width-12)/2; label:"执行模型"; visible: openaiBase.text.length > 0 || anthropicBase.text.length > 0; field.onTextChanged: root.scheduleProfileSave() }
                            }
                            Column {
                                width: parent.width; spacing: 10; visible: providerId.text === "custom"
                                SectionTitle { width: parent.width; title: "自定义兼容接口"; subtitle: "只有自建或未收录服务商才需要填写。" }
                                LabeledField { id: customChatEndpoint; width:parent.width; label:"聊天接口"; text: chatEndpoint.text; onTextChanged: if (visible) chatEndpoint.text = text }
                                Row {
                                    width: parent.width; spacing: 12
                                    LabeledField { id: customOpenAiBase; width:(parent.width-12)/2; label:"OpenAI 兼容地址"; text: openaiBase.text; onTextChanged: if (visible) openaiBase.text = text }
                                    LabeledField { id: customAnthropicBase; width:(parent.width-12)/2; label:"Anthropic 兼容地址"; text: anthropicBase.text; onTextChanged: if (visible) anthropicBase.text = text }
                                }
                            }
                            Item { width: 1; height: 74 }
                        }
                    }

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 9
                        PrimaryButton { text: bridge.tr("connections.test_chat"); subtle: true; visible: chatEndpoint.text.length > 0; onClicked: bridge.testProvider(root.profileMap()) }
                        PrimaryButton { text: bridge.tr("connections.delete_connection"); danger: true; visible: profileId.text.length > 0 && !profileId.text.startsWith("builtin:"); onClicked: { if (bridge.deleteProvider(profileId.text)) root.load("") } }
                        Item { Layout.fillWidth: true }
                        PrimaryButton { text: bridge.tr("common.close"); subtle: true; onClicked: root.closeRequested() }
                    }
                }
            }
            }
        }
    ]

    Connections {
        target: bridge
        function onCliInstallFinished(cliId, ok, message) {
            if (ok && cliId === root.routingCliId)
                root.load(profileId.text)
        }
    }
}
