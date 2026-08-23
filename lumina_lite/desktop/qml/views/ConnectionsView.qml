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
    statusText: bridge.configuration.deferred
                ? bridge.system.tr("settings.changes_deferred.status") : ""
    glyph: "\uE968"
    property var snapshot: ({})
    property var items: []
    property var chatChoices: []
    property var executionChoices: []
    property var cliChoices: []
    property var authChoices: []
    property var accountStatus: bridge.connections.agentAccountStatus
    property var extensionStatus: bridge.connections.agentExtensionStatus
    property alias chatAssignment: routingPanel.chatAssignmentControl
    property alias executionCli: routingPanel.executionCliControl
    property alias authMode: routingPanel.authModeControl
    property alias executionAssignment: routingPanel.executionAssignmentControl
    property alias profileList: profileSidebar.profileListControl
    property alias profileId: profileEditor.profileIdField
    property alias providerId: profileEditor.providerIdField
    property alias chatEndpoint: profileEditor.chatEndpointField
    property alias openaiBase: profileEditor.openaiBaseField
    property alias anthropicBase: profileEditor.anthropicBaseField
    property alias executionApi: profileEditor.executionApiField
    property alias profileName: profileEditor.profileNameField
    property alias apiKey: profileEditor.apiKeyField
    property alias chatModel: profileEditor.chatModelField
    property alias executionModel: profileEditor.executionModelField
    property alias executionApiChoice: profileEditor.executionApiChoiceControl
    property alias contextTokens: profileEditor.contextTokensField
    property alias outputTokens: profileEditor.outputTokensField
    property alias heavyModel: profileEditor.heavyModelField
    property alias balancedModel: profileEditor.balancedModelField
    property alias lightModel: profileEditor.lightModelField
    property alias subagentModel: profileEditor.subagentModelField
    property alias effortLevel: profileEditor.effortLevelField
    property int selectedIndex: 0
    property string pendingInstallCli: ""
    property string routingChatProfileId: ""
    property string routingCliId: ""
    property string routingAuthMode: ""
    property string routingExecutionProfileId: ""
    property bool loadingRouting: true
    property alias loadingProfile: profileEditor.loading
    property alias profileDirty: profileEditor.dirty
    property alias profileSavePending: profileEditor.savePending
    property alias storedApiKey: profileEditor.storedApiKey
    property alias editSessionCounter: profileEditor.sessionCounter
    property alias editSessionId: profileEditor.sessionId
    property alias editRevision: profileEditor.revision
    property alias pendingSaveSessionId: profileEditor.pendingSaveSessionId
    property alias pendingSaveRevision: profileEditor.pendingSaveRevision
    property string pendingDeleteId: ""
    property string pendingDeleteName: ""
    property alias advancedExpanded: profileEditor.advancedExpanded
    property alias profileValidationErrors: profileEditor.validationErrors

    function findChoice(model, value) {
        for (let i = 0; i < model.length; ++i) if (model[i].value === value) return i
        return 0
    }

    function selectedCliInfo() {
        for (const cli of snapshot.clis || []) if (cli.cli_id === routingCliId) return cli
        return ({"name":bridge.system.tr("connections.execution_cli"),"installed":false,"probing":true,"install_available":false,"resolved_path":""})
    }

    function profileIsReadOnly() {
        return profileEditor.isReadOnly()
    }

    function textMaximum(fieldName) {
        const boundaries = snapshot.boundaries || {}
        const text = boundaries.text || {}
        const boundary = text[fieldName] || {}
        return boundary.maxCharacters === undefined
               ? 0 : Number(boundary.maxCharacters)
    }

    function numericMinimum(fieldName) {
        const boundaries = snapshot.boundaries || {}
        const numeric = boundaries.numeric || {}
        const boundary = numeric[fieldName] || {}
        return boundary.minimum === undefined ? 0 : Number(boundary.minimum)
    }

    function numericMaximum(fieldName) {
        const boundaries = snapshot.boundaries || {}
        const numeric = boundaries.numeric || {}
        const boundary = numeric[fieldName] || {}
        return boundary.maximum === undefined ? 0 : Number(boundary.maximum)
    }

    function profileValidationError(fieldName) {
        return profileEditor.validationError(fieldName)
    }

    function validateProfileFields() {
        return profileEditor.validateFields()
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

    function extensionStatusText() {
        const status = extensionStatus || {}
        if (status.loading)
            return bridge.system.tr("connections.extensions.loading")
        if (!status.supported)
            return bridge.system.tr("connections.extensions.unsupported")
        if (!status.verified)
            return bridge.system.tr("connections.extensions.unverified")
        const resources = status.runtime_resources || {}
        return bridge.system.trv(
            "connections.extensions.verified",
            {
                "enabled": String(status.enabled || 0),
                "staged": String(status.staged || 0),
                "resources": String((resources.skills || 0)
                                    + (resources.prompts || 0)
                                    + (resources.themes || 0))
            }
        )
    }

    function beginAccountLogin() {
        accountLoginDialog.open()
        bridge.connections.loginAgentAccount()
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
        routingSelectionTimer.restart()
    }

    function rebuildRoutingCatalog() {
        const nextChatChoices = [{"label":bridge.system.tr("connections.not_selected"),"value":""}]
        for (const item of snapshot.definitions || []) {
            if (item.provider_id === "echo")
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
        snapshot = bridge.connections.providerSnapshot()
        routingChatProfileId = snapshot.chatProfileId || ""
        routingCliId = snapshot.cliId || "lumina_cli"
        routingAuthMode = snapshot.authMode || "api"
        routingExecutionProfileId = snapshot.executionProfileId || ""
        items = snapshot.connectionItems || []
        rebuildRoutingCatalog()
        refreshExecutionOptions(routingAuthMode, routingExecutionProfileId)
        routingSelectionTimer.restart()
        let target = 0
        const preferredId = selectId || routingChatProfileId || routingExecutionProfileId
        if (preferredId) for (let i = 0; i < items.length; ++i) if (items[i].profile_id === preferredId) target = i
        selectedIndex = target
        profileList.currentIndex = target
        beginProfileSession(items[target] || {})
        bridge.connections.refreshAgentExtensions()
        routingLoadedTimer.restart()
    }

    function beginProfileSession(item) {
        profileEditor.beginSession(item)
    }

    function setFields(item) {
        profileEditor.setFields(item)
    }

    function saveRouting() {
        if (loadingRouting)
            return false
        const supportedPermissions = selectedCliInfo().permission_modes || ["plan"]
        let permission = snapshot.permissionMode || "plan"
        if (supportedPermissions.indexOf(permission) < 0)
            permission = supportedPermissions[0]
        return bridge.connections.saveRoutingSettings({
            "cli_id": routingCliId,
            "auth_mode": routingAuthMode,
            "permission_mode": permission,
            "chat_profile_id": routingChatProfileId,
            "execution_profile_id": routingAuthMode === "api" ? routingExecutionProfileId : ""
        })
    }

    function scheduleProfileSave() {
        profileEditor.scheduleSave()
    }

    function persistProfile() {
        return profileEditor.persist()
    }

    function profileMap() {
        return profileEditor.profileMap()
    }

    Timer { id: routingSelectionTimer; interval: 0; repeat: false; onTriggered: root.applyRoutingSelections() }
    Timer { id: routingLoadedTimer; interval: 0; repeat: false; onTriggered: root.loadingRouting = false }
    Timer { id: accountFocusTimer; interval: 0; repeat: false; onTriggered: accountLoginCard.focusFirstAction() }
    Timer { id: routingSaveTimer; interval: 0; repeat: false; onTriggered: root.saveRouting() }
    Component.onCompleted: load("")
    Component.onDestruction: root.persistProfile()
    onCloseRequested: root.persistProfile()
    Connections {
        target: bridge.connections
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
                    profileEditor.retrySave()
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
                profileEditor.retrySave()
        }
        function onProviderDeleteFinished(ok, profileId, error) {
            if (ok)
                root.load("")
        }
    }

    function refreshCatalogs() {
        const nextSnapshot = bridge.connections.providerSnapshot()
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
            onAccepted: bridge.connections.installCli(root.pendingInstallCli)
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
            onAccepted: bridge.connections.deleteProvider(root.pendingDeleteId)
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
            onOpened: accountFocusTimer.restart()
            contentItem: ScrollView {
                id: accountLoginScroll
                clip: true
                contentWidth: availableWidth
                AgentAccountCard {
                    id: accountLoginCard
                    width: accountLoginScroll.availableWidth
                    status: root.accountStatus
                    onLoginRequested: root.beginAccountLogin()
                    onCancelRequested: bridge.connections.cancelAgentAccountLogin()
                    onRefreshRequested: bridge.connections.refreshAgentAccountStatus()
                }
            }
        },
        ColumnLayout {
            anchors.fill: parent
            anchors.margins: 18
            spacing: 16

            ConnectionsRoutingPanel {
                id: routingPanel
                Layout.fillWidth: true
                controller: root
                onInstallRequested: installDialog.open()
                onAccountDetailsRequested: accountLoginDialog.open()
            }

            RowLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                spacing: 16

            ConnectionsProfileList {
                id: profileSidebar
                controller: root
            }

            ConnectionsProfileEditor {
                id: profileEditor
                controller: root
                onDeleteRequested: deleteDialog.open()
            }
            }
        }
    ]

    Connections {
        target: bridge.connections
        function onCliInstallFinished(cliId, ok, message) {
            if (ok && cliId === root.routingCliId)
                root.refreshCatalogs()
        }
    }
}
