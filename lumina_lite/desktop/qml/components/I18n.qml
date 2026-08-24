pragma Singleton
import QtQuick

QtObject {
    readonly property int revision: bridge.system.translationRevision

    function tr(key) {
        const dependency = revision
        return bridge.system.tr(key)
    }

    function trv(key, values) {
        const dependency = revision
        return bridge.system.trv(key, values)
    }
}
