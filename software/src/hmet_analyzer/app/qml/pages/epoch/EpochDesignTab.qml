import QtQuick
import QtQuick.Layouts
import Theme
import components

// Experiment design tab inside Epoch Labels (factors & levels editor).
Rectangle {
    id: root

    required property var vm
    property var draftFactors: []

    function syncFromVm() {
        const src = root.vm ? (root.vm.designFactors || []) : []
        const copy = []
        for (let i = 0; i < src.length; i++) {
            const f = src[i]
            const levels = []
            for (let j = 0; j < (f.levels || []).length; j++)
                levels.push({ id: f.levels[j].id || "", name: f.levels[j].name || "" })
            copy.push({ id: f.id || "", name: f.name || "", levels: levels })
        }
        root.draftFactors = copy
    }

    Connections {
        target: root.vm
        function onDesignChanged() { root.syncFromVm() }
    }
    Component.onCompleted: syncFromVm()

    color: Theme.bgCanvas

    Flickable {
        anchors.fill: parent
        anchors.margins: Theme.sp6
        clip: true
        contentWidth: Math.min(width, 840)
        contentHeight: col.implicitHeight + Theme.sp6
        boundsBehavior: Flickable.StopAtBounds

        Column {
            id: col
            width: Math.min(parent.width, 840)
            spacing: Theme.sp4

            RowLayout {
                width: parent.width
                Column {
                    Layout.fillWidth: true
                    spacing: 2
                    Text {
                        text: qsTr("Experiment design")
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsSection
                        font.weight: Font.DemiBold
                    }
                    Text {
                        text: qsTr("Define factors and levels used for epoch labelling and statistics.")
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                    }
                }
                Button {
                    text: qsTr("+ Add factor")
                    variant: "secondary"
                    size: "sm"
                    onClicked: {
                        const next = root.draftFactors.slice()
                        next.push({ id: "", name: qsTr("Factor %1").arg(next.length + 1), levels: [{ id: "", name: qsTr("Level 1") }] })
                        root.draftFactors = next
                    }
                }
                Button {
                    text: qsTr("Save design")
                    variant: "primary"
                    size: "sm"
                    onClicked: root.vm.saveDesign(root.draftFactors)
                }
            }

            Repeater {
                model: root.draftFactors
                delegate: Card {
                    id: factorCard
                    required property int index
                    required property var modelData
                    width: col.width

                    Column {
                        width: parent.width
                        spacing: Theme.sp3

                        RowLayout {
                            width: parent.width
                            spacing: Theme.sp2
                            Input {
                                Layout.fillWidth: true
                                text: factorCard.modelData.name
                                placeholderText: qsTr("Factor name")
                                onTextChanged: {
                                    if (root.draftFactors[factorCard.index])
                                        root.draftFactors[factorCard.index].name = text
                                }
                            }
                            Button {
                                text: qsTr("+ Level")
                                variant: "secondary"
                                size: "sm"
                                onClicked: {
                                    const next = root.draftFactors.slice()
                                    const lv = next[factorCard.index].levels.slice()
                                    lv.push({ id: "", name: qsTr("Level %1").arg(lv.length + 1) })
                                    next[factorCard.index] = {
                                        id: next[factorCard.index].id,
                                        name: next[factorCard.index].name,
                                        levels: lv
                                    }
                                    root.draftFactors = next
                                }
                            }
                            IconButton {
                                icon: "x"
                                onClicked: {
                                    const next = root.draftFactors.slice()
                                    next.splice(factorCard.index, 1)
                                    root.draftFactors = next
                                }
                            }
                        }

                        Flow {
                            width: parent.width
                            spacing: Theme.sp2
                            Repeater {
                                model: factorCard.modelData.levels || []
                                delegate: Row {
                                    required property int index
                                    required property var modelData
                                    spacing: 4
                                    Input {
                                        width: 140
                                        text: modelData.name
                                        placeholderText: qsTr("Level")
                                        onTextChanged: {
                                            if (root.draftFactors[factorCard.index] && root.draftFactors[factorCard.index].levels[index])
                                                root.draftFactors[factorCard.index].levels[index].name = text
                                        }
                                    }
                                    IconButton {
                                        icon: "x"
                                        size: 28
                                        anchors.verticalCenter: parent.verticalCenter
                                        visible: (factorCard.modelData.levels || []).length > 1
                                        tooltip: qsTr("Remove level")
                                        onClicked: {
                                            const next = root.draftFactors.slice()
                                            const levels = next[factorCard.index].levels.slice()
                                            levels.splice(index, 1)
                                            next[factorCard.index] = {
                                                id: next[factorCard.index].id,
                                                name: next[factorCard.index].name,
                                                levels: levels
                                            }
                                            root.draftFactors = next
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
