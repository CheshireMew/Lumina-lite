import QtQuick
import QtQuick.Controls

TextArea {
    id: root

    property int characterLimit: 2147483647
    readonly property int characterCount: text.length
    property bool enforcingCharacterLimit: false
    property string acceptedText: ""

    onTextChanged: {
        if (enforcingCharacterLimit)
            return
        if (characterLimit < 0 || text.length <= characterLimit) {
            acceptedText = text
            return
        }
        const previousText = acceptedText
        const nextText = text
        const previousCursor = cursorPosition
        let prefixLength = 0
        const sharedLength = Math.min(previousText.length, nextText.length)
        while (prefixLength < sharedLength
               && previousText[prefixLength] === nextText[prefixLength])
            prefixLength += 1
        let suffixLength = 0
        const maximumSuffix = Math.min(
            previousText.length - prefixLength,
            nextText.length - prefixLength
        )
        while (suffixLength < maximumSuffix
               && previousText[previousText.length - suffixLength - 1]
                  === nextText[nextText.length - suffixLength - 1])
            suffixLength += 1
        const preservedLength = prefixLength + suffixLength
        const admittedLength = Math.max(0, characterLimit - preservedLength)
        const insertedEnd = nextText.length - suffixLength
        const admittedText = nextText.slice(
            prefixLength,
            Math.min(insertedEnd, prefixLength + admittedLength)
        )
        const suffix = suffixLength > 0
            ? previousText.slice(previousText.length - suffixLength)
            : ""
        enforcingCharacterLimit = true
        text = previousText.slice(0, prefixLength) + admittedText + suffix
        cursorPosition = Math.min(
            prefixLength + admittedText.length,
            Math.min(previousCursor, characterLimit)
        )
        acceptedText = text
        enforcingCharacterLimit = false
    }

    onCharacterLimitChanged: {
        if (enforcingCharacterLimit
                || characterLimit < 0
                || text.length <= characterLimit) {
            acceptedText = text
            return
        }
        const previousCursor = cursorPosition
        enforcingCharacterLimit = true
        text = text.slice(0, characterLimit)
        cursorPosition = Math.min(previousCursor, characterLimit)
        acceptedText = text
        enforcingCharacterLimit = false
    }
}
