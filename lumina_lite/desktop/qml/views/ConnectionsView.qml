import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../components"

OverlayShell {
    id: root
    objectName: "connectionsView"
    title: bridge.system.tr("connections.title")
    subtitle: bridge.system.tr("connections.subtitle")
    statusText: bridge.settings.configMutationDeferred
                ? bridge.system.tr("settings.changes_deferred.status") : ""
    glyph: "\uE968"
    property var snapshot: ({})
    property var items: []
    property var chatChoices: []
    property var executionChoices: []
    property var cliChoices: []
    property var authChoices: []
    property var accountStatus: bridge.settings.agentAccountStatus
    property int selectedIndex: 0
    property string pendingInstallCli: ""
    property string routingChatProfileId: ""
    property string routingCliId: ""
    property string routingAuthMode: ""
    property string routingExecutionProfileId: ""
    property bool loadingRouting: true
    property bool loadingProfile: true
    property bool profileDirty: false
    property bool profileSavePending: false
    property string storedApiKey: ""
    property int editSessionCounter: 0
    property string editSessionId: ""
    property int editRevision: 0
    property string pendingSaveSessionId: ""
    property int pendingSaveRevision: -1
    property string pendingDeleteId: ""
    property string pendingDeleteName: ""
    property bool advancedExpanded: false
    property var profileValidationErrors: ({})

    function findChoice(model, value) {
        for (let i = 0; i < model.length; ++i) if (model[i].value === value) return i
        return 0
    }

    function selectedCliInfo() {
        for (const cli of snapshot.clis || []) if (cli.cli_id === routingCliId) return cli
        return ({"name":bridge.system.tr("connections.execution_cli"),"installed":false,"probing":true,"install_available":false,"resolved_path":""})
    }

    function profileIsReadOnly() {
        return providerId.text === "pollinations" || providerId.text === "echo"
    }

    function textMaximum(fieldName, fallback) {
        const boundaries = snapshot.boundaries || {}
        const text = boundaries.text || {}
        const boundary = text[fieldName] || {}
        return Number(boundary.maxCharacters || fallback)
    }

    function numericMinimum(fieldName, fallback) {
        const boundaries = snapshot.boundaries || {}
        const numeric = boundaries.numeric || {}
        const boundary = numeric[fieldName] || {}
        return Number(boundary.minimum === undefined ? fallback : boundary.minimum)
    }

    function numericMaximum(fieldName, fallback) {
        const boundaries = snapshot.boundaries || {}
        const numeric = boundaries.numeric || {}
        const boundary = numeric[fieldName] || {}
        return Number(boundary.maximum === undefined ? fallback : boundary.maximum)
    }

    function profileValidationError(fieldName) {
        return profileValidationErrors[fieldName] || ""
    }

    function validateProfileFields() {
        const errors = {}
        if (!profileName.text.trim())
            errors.profileName = bridge.system.tr("connections.name_required")
        function validateWholeNumber(fieldName, field, boundaryName) {
            const minimum = root.numericMinimum(boundaryName, 1)
            const maximum = root.numericMaximum(boundaryName, 2147483647)
            const raw = field.text.trim()
            const value = Number(raw)
            if (raw.length === 0 || !isFinite(value)
                    || Math.floor(value) !== value
                    || value < minimum || value > maximum) {
                errors[fieldName] = bridge.system.trv(
                    "settings.validation.integer_range",
                    {
                        "field": field.label,
                        "minimum": String(minimum),
                        "maximum": String(maximum)
                    }
                )
            }
        }
        validateWholeNumber(
            "contextTokens",
            contextTokens,
            "context_window_tokens"
        )
        validateWholeNumber(
            "outputTokens",
            outputTokens,
            "max_output_tokens"
        )
        profileValidationErrors = errors
        return Object.keys(errors).length === 0
    }

    function cliStatusText() {
        const cli = selectedCliInfo()
        if (cli.probing)
            return bridge.system.trv("connections.cli.probing", {"name": cli.name})
        if (cli.installed) {
            if (cli.bundled) return bridge.system.trv("connections.cli.bundled", {"name": cli.name})
            return bridge.system.trv("connections.cli.detected", {"name": cli.name, "version": cli.version ? " · " + cli.version : ""})
        }
        return bridge.system.trv("connections.cli.missing", {"name": cli.name})
    }

    function beginAccountLogin() {
        accountLoginDialog.open()
        bridge.settings.loginAgentAccount()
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
            nextAuthChoices.push({"label": mode === "account" ? bridge.system.tr("connections.auth.account") : bridge.system.tr("connections.auth.api"), "value": mode})
        const nextExecutionChoices = [{"label":bridge.system.tr("connections.not_selected"),"value":""}]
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
        snapshot = bridge.settings.providerSnapshot()
        routingChatProfileId = snapshot.chatProfileId || ""
        routingCliId = snapshot.cliId || "lumina_cli"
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
        beginProfileSession(items[target] || {})
        Qt.callLater(function() { root.loadingRouting = false })
    }

    function beginProfileSession(item) {
        editSessionCounter += 1
        editSessionId = "provider-editor-" + editSessionCounter
        editRevision = 0
        setFields(item)
    }

    function setFields(item) {
        loadingProfile = true
        profileValidationErrors = ({})
        profileId.text = item.profile_id || ""
        providerId.text = item.provider_id || "custom"
        profileName.text = item.name || ""
        storedApiKey = item.api_key || ""
        apiKey.text = bridge.system.maskSecret(storedApiKey)
        chatEndpoint.text = item.chat_endpoint || ""
        chatModel.text = item.chat_model || ""
        contextTokens.text = String(item.context_window_tokens || 16384)
        outputTokens.text = String(item.max_output_tokens || 2048)
        openaiBase.text = item.openai_base_url || ""
        anthropicBase.text = item.anthropic_base_url || ""
        executionApi.text = item.execution_api || "openai-completions"
        executionApiChoice.currentIndex = findChoice(
            executionApiChoice.model,
            executionApi.text
        )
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
        return bridge.settings.saveRoutingSettings({
            "cli_id": routingCliId,
            "auth_mode": routingAuthMode,
            "permission_mode": permission,
            "chat_profile_id": routingChatProfileId,
            "execution_profile_id": routingAuthMode === "api" ? routingExecutionProfileId : ""
        })
    }

    function scheduleProfileSave() {
        if (loadingProfile || providerId.text === "pollinations" || providerId.text === "echo")
            return
        editRevision += 1
        profileDirty = true
        if (!validateProfileFields()) {
            profileSaveTimer.stop()
            return
        }
        profileSaveTimer.restart()
    }

    function persistProfile() {
        if (loadingProfile || !profileDirty || profileSavePending)
            return true
        if (!validateProfileFields())
            return false
        const payload = profileMap()
        payload["_edit_session_id"] = editSessionId
        payload["_edit_revision"] = editRevision
        if (!bridge.settings.saveProvider(payload))
            return false
        profileSavePending = true
        pendingSaveSessionId = editSessionId
        pendingSaveRevision = editRevision
        profileDirty = false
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
            "execution_api": executionApi.text,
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
    Connections {
        target: bridge.settings
        function onOptionsChanged() { root.refreshCatalogs() }
        function onProviderSaveFinished(requestId, revision, sourceProfileId, ok, savedId, error) {
            if (requestId !== root.pendingSaveSessionId || revision !== root.pendingSaveRevision)
                return
            root.profileSavePending = false
            root.pendingSaveSessionId = ""
            root.pendingSaveRevision = -1
            if (!ok) {
                if (requestId === root.editSessionId)
                    root.profileDirty = true
                if (root.profileDirty)
                    profileSaveTimer.restart()
                return
            }
            if (requestId === root.editSessionId) {
                root.loadingProfile = true
                profileId.text = savedId
                if (!apiKey.field.activeFocus)
                    apiKey.text = bridge.system.maskSecret(root.storedApiKey)
                root.loadingProfile = false
            }
            root.refreshCatalogs()
            if (root.profileDirty || (requestId === root.editSessionId && root.editRevision > revision))
                profileSaveTimer.restart()
        }
        function onProviderDeleteFinished(ok, profileId, error) {
            if (ok)
                root.load("")
        }
    }

    function refreshCatalogs() {
        const nextSnapshot = bridge.settings.providerSnapshot()
        snapshot = nextSnapshot
        items = nextSnapshot.connectionItems || []
        rebuildRoutingCatalog()
        refreshExecutionOptions(routingAuthMode, routingExecutionProfileId)
    }

    contentItem: [
        Dialog {
            id: installDialog
            parent: Overlay.overlay
            anchors.centerIn: parent
            width: 420
            modal: true
            title: bridge.system.tr("connections.install_cli.title")
            standardButtons: Dialog.Ok | Dialog.Cancel
            onAccepted: bridge.settings.installCli(root.pendingInstallCli)
            contentItem: Text {
                text: bridge.system.trv("connections.install_cli.detail", {"name": root.selectedCliInfo().name || bridge.system.tr("connections.selected_cli")})
                color: Theme.text
                font.family: Theme.font
                font.pixelSize: 13
                wrapMode: Text.Wrap
                width: 380
            }
        },
        Dialog {
            id: deleteDialog
            parent: Overlay.overlay
            anchors.centerIn: parent
            width: 440
            modal: true
            title: bridge.system.tr("connections.delete_connection")
            standardButtons: Dialog.Ok | Dialog.Cancel
            onAccepted: bridge.settings.deleteProvider(root.pendingDeleteId)
            contentItem: Text {
                width: 400
                text: bridge.system.trv("connections.delete_connection_confirm", {"name": root.pendingDeleteName})
                color: Theme.text
                font.family: Theme.font
                font.pixelSize: 13
                wrapMode: Text.Wrap
            }
        },
        Dialog {
            id: accountLoginDialog
            parent: Overlay.overlay
            anchors.centerIn: parent
            width: Math.min(620, parent.width - 40)
            height: Math.min(540, parent.height - 40)
            modal: true
            title: bridge.system.tr("connections.account_login.title")
            standardButtons: Dialog.Close
            onOpened: Qt.callLater(accountLoginCard.focusFirstAction)
            contentItem: ScrollView {
                id: accountLoginScroll
                clip: true
                contentWidth: availableWidth
                AgentAccountCard {
                    id: accountLoginCard
                    width: accountLoginScroll.availableWidth
                    status: root.accountStatus
                    onLoginRequested: root.beginAccountLogin()
                    onCancelRequested: bridge.settings.cancelAgentAccountLogin()
                    onRefreshRequested: bridge.settings.refreshAgentAccountStatus()
                }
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
                        title: bridge.system.tr("connections.routing.title")
                        subtitle: bridge.system.tr("connections.routing.subtitle")
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 12
                        LabeledCombo {
                            id: chatAssignment
                            objectName: "chatAssignmentCombo"
                            Layout.fillWidth: true
                            Layout.preferredWidth: 240
                            label: bridge.system.tr("connections.routing.chat")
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
                            label: bridge.system.tr("connections.execution_cli")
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
                            label: bridge.system.tr("connections.execution_auth")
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
                            label: bridge.system.tr("connections.routing.execution")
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
                            color: root.selectedCliInfo().probing ? Theme.textMuted : (root.selectedCliInfo().installed ? Theme.accent : Theme.warning)
                            font.family: Theme.font
                            font.pixelSize: 12
                            elide: Text.ElideMiddle
                        }
                        PrimaryButton {
                            text: bridge.system.tr("connections.rescan_cli")
                            subtle: true
                            enabled: !root.selectedCliInfo().probing
                            onClicked: {
                                root.persistProfile()
                                bridge.settings.rescanCliCatalogs()
                            }
                        }
                        PrimaryButton {
                            text: bridge.system.tr("connections.install_cli")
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

            AgentAccountCard {
                id: compactAccountCard
                Layout.fillWidth: true
                Layout.preferredHeight: implicitHeight
                visible: root.routingAuthMode === "account"
                compact: true
                status: root.accountStatus
                onLoginRequested: root.beginAccountLogin()
                onCancelRequested: bridge.settings.cancelAgentAccountLogin()
                onRefreshRequested: bridge.settings.refreshAgentAccountStatus()
                onDetailsRequested: accountLoginDialog.open()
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
                    Text { text: bridge.system.tr("connections.profiles"); color: Theme.textMuted; font.family: Theme.font; font.pixelSize: 11; font.weight: Font.DemiBold; Layout.leftMargin: 8; Layout.topMargin: 6 }
                    ListView {
                        id: profileList
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        spacing: 4
                        model: root.items
                        delegate: Button {
                            id: profileButton
                            width: profileList.width
                            height: 54
                            hoverEnabled: true
                            contentItem: Column {
                                leftPadding: 10
                                anchors.verticalCenter: parent.verticalCenter
                                Text { text: modelData.name || bridge.system.tr("connections.unnamed_connection"); color: index === root.selectedIndex ? Theme.text : Theme.textMuted; font.family: Theme.font; font.pixelSize: 13; font.weight: index === root.selectedIndex ? Font.DemiBold : Font.Normal; elide: Text.ElideRight; width: parent.width - 14 }
                                Text { text: modelData.api_key ? bridge.system.tr("connections.configured") : bridge.system.tr("connections.provider_preset"); color: index === root.selectedIndex ? Theme.accent : Theme.textFaint; font.family: Theme.font; font.pixelSize: 10 }
                            }
                            background: Rectangle { radius: 12; color: index === root.selectedIndex ? "#20E8799A" : (profileButton.hovered ? "#0FFFFFFF" : "transparent"); border.width: index === root.selectedIndex ? 1 : 0; border.color: "#35E8799A" }
                            onClicked: {
                                if (!root.persistProfile())
                                    return
                                root.selectedIndex = index
                                profileList.currentIndex = index
                                root.beginProfileSession(modelData)
                            }
                        }
                    }
                    PrimaryButton {
                        Layout.fillWidth: true
                        text: bridge.system.tr("connections.new_connection")
                        glyph: "\uE710"
                        subtle: true
                        onClicked: {
                            if (!root.persistProfile())
                                return
                            root.beginProfileSession({"provider_id":"custom","name":bridge.system.tr("connections.unnamed_connection")})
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
                            TextField {
                                id: profileId
                                visible: false
                                maximumLength: root.textMaximum("profile_id", 256)
                            }
                            TextField {
                                id: providerId
                                visible: false
                                maximumLength: root.textMaximum("provider_id", 256)
                            }
                            TextField {
                                id: chatEndpoint
                                visible: false
                                maximumLength: root.textMaximum("chat_endpoint", 4096)
                                onTextChanged: root.scheduleProfileSave()
                            }
                            TextField {
                                id: openaiBase
                                visible: false
                                maximumLength: root.textMaximum("openai_base_url", 4096)
                                onTextChanged: root.scheduleProfileSave()
                            }
                            TextField {
                                id: anthropicBase
                                visible: false
                                maximumLength: root.textMaximum("anthropic_base_url", 4096)
                                onTextChanged: root.scheduleProfileSave()
                            }
                            TextField {
                                id: executionApi
                                visible: false
                                text: "openai-completions"
                                maximumLength: root.textMaximum("execution_api", 256)
                                onTextChanged: root.scheduleProfileSave()
                            }
                            SectionTitle { width: parent.width; title: bridge.system.tr("connections.provider.title"); subtitle: bridge.system.tr("connections.provider.subtitle") }
                            LabeledField {
                                id: profileName
                                width: parent.width
                                label: bridge.system.tr("connections.connection_name")
                                readOnly: root.profileIsReadOnly()
                                errorText: root.profileValidationError("profileName")
                                field.maximumLength: root.textMaximum("name", 1024)
                                field.onTextChanged: root.scheduleProfileSave()
                            }
                            LabeledField {
                                id: apiKey
                                objectName: "apiKeyField"
                                width: parent.width
                                label: bridge.system.tr("connections.api_key")
                                echoMode: field.activeFocus ? TextInput.Password : TextInput.Normal
                                visible: providerId.text !== "pollinations" && providerId.text !== "echo"
                                field.maximumLength: root.textMaximum("api_key", 16384)
                                field.onActiveFocusChanged: {
                                    if (field.activeFocus) {
                                        apiKey.text = root.storedApiKey
                                        field.selectAll()
                                    } else {
                                        apiKey.text = bridge.system.maskSecret(root.storedApiKey)
                                    }
                                }
                                field.onTextEdited: {
                                    root.storedApiKey = text
                                    root.scheduleProfileSave()
                                }
                            }
                            Row {
                                width: parent.width; spacing: 12
                                LabeledField {
                                    id: chatModel
                                    width:(parent.width-12)/2
                                    label:bridge.system.tr("connections.chat_model")
                                    visible: chatEndpoint.text.length > 0
                                    readOnly: root.profileIsReadOnly()
                                    field.maximumLength: root.textMaximum("chat_model", 512)
                                    field.onTextChanged: root.scheduleProfileSave()
                                }
                                LabeledField {
                                    id: executionModel
                                    width:(parent.width-12)/2
                                    label:bridge.system.tr("connections.execution_model")
                                    visible: openaiBase.text.length > 0 || anthropicBase.text.length > 0
                                    readOnly: root.profileIsReadOnly()
                                    field.maximumLength: root.textMaximum("execution_model", 512)
                                    field.onTextChanged: root.scheduleProfileSave()
                                }
                            }
                            Column {
                                width: parent.width; spacing: 10; visible: providerId.text === "custom"
                                SectionTitle { width: parent.width; title: bridge.system.tr("connections.custom.title"); subtitle: bridge.system.tr("connections.custom.subtitle") }
                                LabeledCombo {
                                    id: executionApiChoice
                                    width: parent.width
                                    label: bridge.system.tr("connections.execution_api")
                                    model: [
                                        {"label": bridge.system.tr("connections.execution_api.completions"), "value": "openai-completions"},
                                        {"label": bridge.system.tr("connections.execution_api.responses"), "value": "openai-responses"},
                                        {"label": bridge.system.tr("connections.execution_api.anthropic"), "value": "anthropic-messages"}
                                    ]
                                    combo.textRole: "label"
                                    combo.valueRole: "value"
                                    combo.onActivated: executionApi.text = currentValue
                                }
                                LabeledField {
                                    id: customChatEndpoint
                                    width:parent.width
                                    label:bridge.system.tr("connections.custom.chat_endpoint")
                                    text: chatEndpoint.text
                                    field.maximumLength: root.textMaximum("chat_endpoint", 4096)
                                    onTextChanged: if (visible) chatEndpoint.text = text
                                }
                                Row {
                                    width: parent.width; spacing: 12
                                    LabeledField {
                                        id: customOpenAiBase
                                        width:(parent.width-12)/2
                                        label:bridge.system.tr("connections.custom.openai_base")
                                        text: openaiBase.text
                                        field.maximumLength: root.textMaximum("openai_base_url", 4096)
                                        onTextChanged: if (visible) openaiBase.text = text
                                    }
                                    LabeledField {
                                        id: customAnthropicBase
                                        width:(parent.width-12)/2
                                        label:bridge.system.tr("connections.custom.anthropic_base")
                                        text: anthropicBase.text
                                        field.maximumLength: root.textMaximum("anthropic_base_url", 4096)
                                        onTextChanged: if (visible) anthropicBase.text = text
                                    }
                                }
                            }
                            PrimaryButton {
                                objectName: "connectionAdvancedToggle"
                                text: root.advancedExpanded
                                      ? bridge.system.tr("connections.advanced.hide")
                                      : bridge.system.tr("connections.advanced.show")
                                glyph: root.advancedExpanded ? "\uE70D" : "\uE70E"
                                subtle: true
                                onClicked: root.advancedExpanded = !root.advancedExpanded
                            }
                            Column {
                                width: parent.width
                                spacing: 12
                                visible: root.advancedExpanded
                                SectionTitle {
                                    width: parent.width
                                    title: bridge.system.tr("connections.advanced.title")
                                    subtitle: bridge.system.tr("connections.advanced.subtitle")
                                }
                                Row {
                                    width: parent.width
                                    spacing: 12
                                    visible: chatEndpoint.text.length > 0
                                    LabeledField {
                                        id: contextTokens
                                        objectName: "contextTokensField"
                                        width: (parent.width-12)/2
                                        label: bridge.system.tr(
                                            "connections.context_window_tokens"
                                        )
                                        readOnly: root.profileIsReadOnly()
                                        errorText: root.profileValidationError(
                                            "contextTokens"
                                        )
                                        field.validator: IntValidator {
                                            bottom: root.numericMinimum(
                                                "context_window_tokens",
                                                2048
                                            )
                                            top: root.numericMaximum(
                                                "context_window_tokens",
                                                4194304
                                            )
                                        }
                                        field.onTextChanged: root.scheduleProfileSave()
                                    }
                                    LabeledField {
                                        id: outputTokens
                                        objectName: "outputTokensField"
                                        width: (parent.width-12)/2
                                        label: bridge.system.tr(
                                            "connections.max_output_tokens"
                                        )
                                        readOnly: root.profileIsReadOnly()
                                        errorText: root.profileValidationError(
                                            "outputTokens"
                                        )
                                        field.validator: IntValidator {
                                            bottom: root.numericMinimum(
                                                "max_output_tokens",
                                                256
                                            )
                                            top: root.numericMaximum(
                                                "max_output_tokens",
                                                1048576
                                            )
                                        }
                                        field.onTextChanged: root.scheduleProfileSave()
                                    }
                                }
                                Text {
                                    width: parent.width
                                    visible: anthropicBase.text.length > 0
                                    text: bridge.system.tr(
                                        "connections.advanced.claude_detail"
                                    )
                                    color: Theme.textMuted
                                    font.family: Theme.font
                                    font.pixelSize: 11
                                    wrapMode: Text.Wrap
                                }
                                Row {
                                    width: parent.width
                                    spacing: 12
                                    visible: anthropicBase.text.length > 0
                                    LabeledField {
                                        id: heavyModel
                                        width: (parent.width-12)/2
                                        label: bridge.system.tr(
                                            "connections.heavy_model"
                                        )
                                        readOnly: root.profileIsReadOnly()
                                        field.maximumLength: root.textMaximum("heavy_model", 512)
                                        field.onTextChanged: root.scheduleProfileSave()
                                    }
                                    LabeledField {
                                        id: balancedModel
                                        width: (parent.width-12)/2
                                        label: bridge.system.tr(
                                            "connections.balanced_model"
                                        )
                                        readOnly: root.profileIsReadOnly()
                                        field.maximumLength: root.textMaximum("balanced_model", 512)
                                        field.onTextChanged: root.scheduleProfileSave()
                                    }
                                }
                                Row {
                                    width: parent.width
                                    spacing: 12
                                    visible: anthropicBase.text.length > 0
                                    LabeledField {
                                        id: lightModel
                                        width: (parent.width-12)/2
                                        label: bridge.system.tr(
                                            "connections.light_model"
                                        )
                                        readOnly: root.profileIsReadOnly()
                                        field.maximumLength: root.textMaximum("light_model", 512)
                                        field.onTextChanged: root.scheduleProfileSave()
                                    }
                                    LabeledField {
                                        id: subagentModel
                                        width: (parent.width-12)/2
                                        label: bridge.system.tr(
                                            "connections.subagent_model"
                                        )
                                        readOnly: root.profileIsReadOnly()
                                        field.maximumLength: root.textMaximum("subagent_model", 512)
                                        field.onTextChanged: root.scheduleProfileSave()
                                    }
                                }
                                LabeledField {
                                    id: effortLevel
                                    width: parent.width
                                    visible: anthropicBase.text.length > 0
                                    label: bridge.system.tr(
                                        "connections.effort_level"
                                    )
                                    readOnly: root.profileIsReadOnly()
                                    field.maximumLength: root.textMaximum("effort_level", 256)
                                    field.onTextChanged: root.scheduleProfileSave()
                                }
                            }
                            Item { width: 1; height: 74 }
                        }
                    }

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 9
                        PrimaryButton { text: bridge.system.tr("connections.test_chat"); subtle: true; visible: chatEndpoint.text.length > 0; enabled: !bridge.settings.connectionTestBusy && !root.profileSavePending; onClicked: bridge.settings.testProvider(root.profileMap()) }
                        PrimaryButton {
                            text: bridge.system.tr("connections.delete_connection")
                            danger: true
                            visible: profileId.text.length > 0 && !profileId.text.startsWith("builtin:")
                            enabled: !root.profileSavePending
                            onClicked: {
                                root.pendingDeleteId = profileId.text
                                root.pendingDeleteName = profileName.text
                                deleteDialog.open()
                            }
                        }
                        Item { Layout.fillWidth: true }
                        PrimaryButton { text: bridge.system.tr("common.close"); subtle: true; onClicked: root.closeRequested() }
                    }
                }
            }
            }
        }
    ]

    Connections {
        target: bridge.settings
        function onCliInstallFinished(cliId, ok, message) {
            if (ok && cliId === root.routingCliId)
                root.refreshCatalogs()
        }
    }
}
