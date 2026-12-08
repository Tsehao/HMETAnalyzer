import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as QQC
import Theme
import components

// Batch download dialog (draft: #scrim / #dlg). Replaces the single-item consent overlay.
// Step 1 picks the items (grouped cards that flip when selected). Step 2 is the save location,
// the usage restrictions and the other terms, with two confirmations that stay outside the
// scroll area. Single mode (one row's Download button) opens on step 2 with no step dots.
//
// Data flow: the view model's downloadDialogItems is read ONCE when the dialog opens (`shown`
// turns true). The Repeater models are plain arrays set at that moment and never rebuilt while
// the dialog is open, so card identity and flip state survive selection changes. Selection is
// kept in `selected`; the cards are updated by hand (immediately, or on a stagger).
//
// Clicking the scrim does nothing; Esc closes; Tab stays inside the panel.
Item {
    id: root
    objectName: "downloadBatchDialog"

    // The SettingsViewModel. `shown` mirrors vm.downloadDialogOpen (set by the page).
    property var vm: null
    property bool shown: false
    // The control that opened the dialog; it gets focus back when the dialog closes.
    property var returnItem: null

    // Snapshot taken at open time.
    property var _items: []
    property bool _single: false
    property var _modelCards: []
    property var _libraryCards: []
    property var _restrictedAll: []
    property var _otherAll: []
    property var _restrictedLeft: []
    property var _restrictedRight: []
    property var _otherLeft: []
    property var _otherRight: []
    // Step 2 shows only the selected items; one item opens its terms card by default.
    property bool _onlyOne: false

    // Selection (state of the step-1 cards) and derived values.
    property var selected: ({})
    property int selectedCount: 0
    property string sizeLabel: ""
    property bool modelFull: false
    property bool libraryFull: false
    property bool allFull: false
    property bool hasRestrictedSelected: false
    property int restrictedCount: 0

    // Step 2 confirmations and the step.
    property bool restrictedOk: false
    property bool termsOk: false
    property bool attentionRestricted: false
    property bool attentionTerms: false
    property bool agreeReady: (!hasRestrictedSelected || restrictedOk) && termsOk
    property string dialogNotice: ""
    property int step: 0

    // Internal bookkeeping.
    property var _cardRefs: ({})
    property var _jobs: []
    property int _stepGen: 0
    property bool _agreeing: false

    readonly property bool _narrow: panel.width < 640
    readonly property int _cols: _narrow ? 2 : 3
    readonly property real _cardW: Math.max(120, (pickCol.width - 10 * (_cols - 1)) / _cols)
    readonly property real _colW: _narrow ? termsCol.width : (termsCol.width - 10) / 2

    visible: shown || scrim.opacity > 0

    // Esc closes the dialog. Tab arrives here only while the panel itself has the focus (just
    // opened). A focused control moves the focus before its parents see the key, so the two
    // fences around the panel send it back inside.
    Keys.onPressed: (event) => {
        if (event.key === Qt.Key_Escape) {
            root._close()
            event.accepted = true
        } else if (event.key === Qt.Key_Tab || event.key === Qt.Key_Backtab) {
            root._focusEdge(event.key === Qt.Key_Tab)
            event.accepted = true
        }
    }

    onShownChanged: {
        if (shown)
            root._openSnapshot()
        else
            root._closeNow()
    }

    Connections {
        target: root.vm
        function onDownloadDestinationChanged() {
            root._resetConfirm()
        }
    }

    // ------------------------------------------------------------------
    // Scrim and panel
    // ------------------------------------------------------------------
    Rectangle {
        id: scrim
        anchors.fill: parent
        color: Qt.rgba(0.0588, 0.0902, 0.1647, 0.35)
        opacity: root.shown ? 1 : 0
        visible: opacity > 0
        Behavior on opacity {
            NumberAnimation {
                duration: Theme.fade(root.shown ? Theme.motion.page : Theme.motion.fast)
                easing.type: Easing.Bezier
                easing.bezierCurve: root.shown ? Theme.easing.decelerate : Theme.easing.accelerate
            }
        }

        // Swallows clicks and wheel events so nothing reaches the page behind. A click on the
        // scrim does nothing: the user may already have ticked many cards.
        MouseArea {
            anchors.fill: parent
            hoverEnabled: true
            acceptedButtons: Qt.AllButtons
            onWheel: (wheel) => { wheel.accepted = true }
        }
    }

    // Keyboard focus must be visible: scroll the step's list to the focused control.
    readonly property Item _focusItem: shown ? Window.activeFocusItem : null
    on_FocusItemChanged: {
        if (_focusItem)
            _reveal(_focusItem)
    }

    // Shift+Tab before the first control lands here and goes to the last one.
    Item {
        objectName: "downloadFocusFenceStart"
        activeFocusOnTab: root.shown
        onActiveFocusChanged: {
            if (activeFocus)
                root._focusEdge(false)
        }
    }

    Rectangle {
        id: panel
        objectName: "downloadDialogPanel"
        anchors.centerIn: parent
        width: Math.min(840, root.width - 48)
        height: Math.min(660, root.height - 48)
        radius: Theme.rLg
        color: Theme.bgSurface
        clip: true
        opacity: root.shown ? 1 : 0
        scale: (root.shown || Theme.reduceMotion) ? 1 : 0.96
        Behavior on opacity {
            NumberAnimation {
                duration: Theme.fade(root.shown ? Theme.motion.page : Theme.motion.fast)
                easing.type: Easing.Bezier
                easing.bezierCurve: root.shown ? Theme.easing.decelerate : Theme.easing.accelerate
            }
        }
        Behavior on scale {
            NumberAnimation {
                duration: Theme.dur(Theme.motion.page)
                easing.type: Easing.Bezier
                easing.bezierCurve: Theme.easing.decelerate
            }
        }

        // ---- header ----
        Item {
            id: headerBox
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            height: hdrRow.implicitHeight + 32

            RowLayout {
                id: hdrRow
                x: 24
                y: 20
                width: headerBox.width - 48
                spacing: 12

                Column {
                    Layout.fillWidth: true
                    spacing: 2
                    Text {
                        id: titleText
                        width: parent.width
                        text: root.step === 0 ? qsTr("Choose what to download") : qsTr("Read the terms and agree")
                        elide: Text.ElideRight
                        color: Theme.textPrimary
                        font.family: Theme.fontDisplay
                        font.pixelSize: Theme.fsCardTitle
                        font.weight: Theme.weightSemibold
                    }
                    Text {
                        width: parent.width
                        wrapMode: Text.WordWrap
                        text: root.step === 0
                              ? qsTr("Click cards to select them. Next shows the terms for the items you picked.")
                              : qsTr("%n item(s) selected. Expand a card to read its terms; full licenses open in your browser.", "", root.selectedCount)
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                    }
                }

                // Step dots (hidden in single mode).
                Row {
                    visible: !root._single
                    Layout.alignment: Qt.AlignTop
                    Layout.topMargin: 10
                    spacing: 6
                    Rectangle {
                        width: root.step === 0 ? 22 : 6
                        height: 6
                        radius: height / 2
                        color: root.step === 0 ? Theme.primary : Theme.borderStrong
                        Behavior on width { NumberAnimation { duration: Theme.dur(Theme.motion.emphasis); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.emphasized } }
                        Behavior on color { ColorAnimation { duration: Theme.motion.emphasis; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.emphasized } }
                    }
                    Rectangle {
                        width: root.step === 1 ? 22 : 6
                        height: 6
                        radius: height / 2
                        color: root.step === 1 ? Theme.primary : Theme.borderStrong
                        Behavior on width { NumberAnimation { duration: Theme.dur(Theme.motion.emphasis); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.emphasized } }
                        Behavior on color { ColorAnimation { duration: Theme.motion.emphasis; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.emphasized } }
                    }
                }
            }
        }

        // ---- stage: the two steps (only one is visible) ----
        Item {
            id: stage
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: headerBox.bottom
            anchors.bottom: agreeBox.top
            clip: true

            Flickable {
                id: pickFlick
                objectName: "downloadPickFlick"
                visible: root.step === 0
                anchors.fill: parent
                clip: true
                contentWidth: width
                contentHeight: pickCol.implicitHeight + 8
                boundsBehavior: Flickable.StopAtBounds
                transform: Translate { id: pickShift }
                QQC.ScrollBar.vertical: QQC.ScrollBar {
                    policy: QQC.ScrollBar.AsNeeded
                    width: 8
                    contentItem: Rectangle {
                        implicitWidth: 6
                        radius: width / 2
                        color: Theme.borderStrong
                    }
                }

                Column {
                    id: pickCol
                    x: 24
                    y: 4
                    width: pickFlick.width - 48
                    spacing: 16

                    // Step 1: model checkpoints
                    Column {
                        width: parent.width
                        spacing: 8
                        visible: root._modelCards.length > 0

                        RowLayout {
                            width: parent.width
                            height: 30
                            spacing: 8
                            Text {
                                text: qsTr("Model checkpoints")
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsLabel
                                font.weight: Font.DemiBold
                            }
                            Badge {
                                text: String(root._modelCards.length)
                                tone: "neutral"
                            }
                            Item { Layout.fillWidth: true }
                            Button {
                                variant: "ghost"
                                size: "sm"
                                text: root.modelFull ? qsTr("Clear") : qsTr("Select all")
                                onClicked: root._setGroup("model")
                            }
                        }
                        Grid {
                            width: parent.width
                            columns: root._cols
                            spacing: 10
                            Repeater {
                                model: root._modelCards
                                delegate: DownloadFlipCard {
                                    id: modelCard
                                    required property var modelData
                                    objectName: "downloadCard_" + modelData.key
                                    cardKey: modelData.key
                                    name: modelData.name
                                    usage: modelData.usage
                                    sizeText: modelData.sizeText
                                    restricted: modelData.restricted === true
                                    badgeText: modelData.restricted === true ? modelData.restrictionShort : modelData.license
                                    checked: root.selected[modelData.key] === true
                                    width: root._cardW
                                    onToggled: root._toggleCard(modelCard)
                                    Component.onCompleted: root._cardRefs[cardKey] = modelCard
                                    Component.onDestruction: {
                                        if (root._cardRefs[cardKey] === modelCard)
                                            delete root._cardRefs[cardKey]
                                    }
                                }
                            }
                        }
                    }

                    // Step 1: third-party libraries
                    Column {
                        width: parent.width
                        spacing: 8
                        visible: root._libraryCards.length > 0

                        RowLayout {
                            width: parent.width
                            height: 30
                            spacing: 8
                            Text {
                                text: qsTr("Third-party open-source libraries")
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsLabel
                                font.weight: Font.DemiBold
                            }
                            Badge {
                                text: String(root._libraryCards.length)
                                tone: "neutral"
                            }
                            Item { Layout.fillWidth: true }
                            Button {
                                variant: "ghost"
                                size: "sm"
                                text: root.libraryFull ? qsTr("Clear") : qsTr("Select all")
                                onClicked: root._setGroup("library")
                            }
                        }
                        Grid {
                            width: parent.width
                            columns: root._cols
                            spacing: 10
                            Repeater {
                                model: root._libraryCards
                                delegate: DownloadFlipCard {
                                    id: libCard
                                    required property var modelData
                                    objectName: "downloadCard_" + modelData.key
                                    cardKey: modelData.key
                                    name: modelData.name
                                    usage: modelData.usage
                                    sizeText: modelData.sizeText
                                    restricted: modelData.restricted === true
                                    badgeText: modelData.restricted === true ? modelData.restrictionShort : modelData.license
                                    checked: root.selected[modelData.key] === true
                                    width: root._cardW
                                    onToggled: root._toggleCard(libCard)
                                    Component.onCompleted: root._cardRefs[cardKey] = libCard
                                    Component.onDestruction: {
                                        if (root._cardRefs[cardKey] === libCard)
                                            delete root._cardRefs[cardKey]
                                    }
                                }
                            }
                        }
                    }
                }
            }

            Flickable {
                id: termsFlick
                objectName: "downloadTermsFlick"
                visible: root.step === 1
                anchors.fill: parent
                clip: true
                contentWidth: width
                contentHeight: termsCol.implicitHeight + 8
                boundsBehavior: Flickable.StopAtBounds
                transform: Translate { id: termsShift }
                QQC.ScrollBar.vertical: QQC.ScrollBar {
                    policy: QQC.ScrollBar.AsNeeded
                    width: 8
                    contentItem: Rectangle {
                        implicitWidth: 6
                        radius: width / 2
                        color: Theme.borderStrong
                    }
                }

                Column {
                    id: termsCol
                    x: 24
                    y: 4
                    width: termsFlick.width - 48
                    spacing: 16

                    // Save location
                    Rectangle {
                        width: parent.width
                        height: locRow.implicitHeight + 20
                        radius: Theme.rMd
                        color: Theme.bgCanvas
                        border.width: 1
                        border.color: Theme.borderDefault

                        RowLayout {
                            id: locRow
                            x: 12
                            y: 10
                            width: parent.width - 24
                            spacing: 10

                            Icon {
                                Layout.alignment: Qt.AlignTop
                                name: "folder"
                                size: 16
                                color: Theme.textSecondary
                            }
                            Column {
                                Layout.fillWidth: true
                                spacing: 2
                                Text {
                                    text: qsTr("Save location")
                                    color: Theme.textPrimary
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fsLabel
                                    font.weight: Font.DemiBold
                                }
                                Text {
                                    width: parent.width
                                    elide: Text.ElideMiddle
                                    text: root.vm ? root.vm.downloadDialogDestination : ""
                                    color: Theme.textSecondary
                                    font.family: Theme.fontMono
                                    font.pixelSize: Theme.fsMicro
                                }
                                Text {
                                    text: root.vm ? root.vm.downloadDialogFreeText : ""
                                    color: Theme.textMuted
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fsCaption
                                }
                            }
                            Button {
                                text: qsTr("Change…")
                                variant: "secondary"
                                size: "sm"
                                onClicked: { if (root.vm) root.vm.browseModelDownloadRoot() }
                            }
                        }
                    }

                    // Usage restrictions (cards open)
                    Column {
                        width: parent.width
                        spacing: 8
                        visible: root._restrictedAll.length > 0

                        Row {
                            spacing: 8
                            Text {
                                text: qsTr("Usage restrictions")
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsLabel
                                font.weight: Font.DemiBold
                            }
                            Badge {
                                text: String(root._restrictedAll.length)
                                tone: "neutral"
                            }
                        }
                        Row {
                            width: parent.width
                            spacing: 10
                            Column {
                                width: root._colW
                                spacing: 10
                                Repeater {
                                    model: root._narrow ? root._restrictedAll : root._restrictedLeft
                                    delegate: DownloadTermCard {
                                        required property var modelData
                                        name: modelData.name
                                        license: modelData.license
                                        sizeText: modelData.sizeText
                                        restrictions: modelData.restrictions
                                        restricted: modelData.restricted === true
                                        summary: modelData.summary
                                        method: modelData.method
                                        source: modelData.source
                                        links: modelData.links
                                        expanded: true
                                        onLinkActivated: (url) => { if (root.vm) root.vm.openExternalUrl(url) }
                                    }
                                }
                            }
                            Column {
                                width: root._colW
                                spacing: 10
                                visible: !root._narrow
                                Repeater {
                                    model: root._restrictedRight
                                    delegate: DownloadTermCard {
                                        required property var modelData
                                        name: modelData.name
                                        license: modelData.license
                                        sizeText: modelData.sizeText
                                        restrictions: modelData.restrictions
                                        restricted: modelData.restricted === true
                                        summary: modelData.summary
                                        method: modelData.method
                                        source: modelData.source
                                        links: modelData.links
                                        expanded: true
                                        onLinkActivated: (url) => { if (root.vm) root.vm.openExternalUrl(url) }
                                    }
                                }
                            }
                        }
                    }

                    // Other terms (collapsed; open when it is the only item)
                    Column {
                        width: parent.width
                        spacing: 8
                        visible: root._otherAll.length > 0

                        Row {
                            spacing: 8
                            Text {
                                text: qsTr("Other terms")
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsLabel
                                font.weight: Font.DemiBold
                            }
                            Badge {
                                text: String(root._otherAll.length)
                                tone: "neutral"
                            }
                        }
                        Row {
                            width: parent.width
                            spacing: 10
                            Column {
                                width: root._colW
                                spacing: 10
                                Repeater {
                                    model: root._narrow ? root._otherAll : root._otherLeft
                                    delegate: DownloadTermCard {
                                        required property var modelData
                                        name: modelData.name
                                        license: modelData.license
                                        sizeText: modelData.sizeText
                                        restrictions: modelData.restrictions
                                        restricted: modelData.restricted === true
                                        summary: modelData.summary
                                        method: modelData.method
                                        source: modelData.source
                                        links: modelData.links
                                        expanded: root._onlyOne
                                        onLinkActivated: (url) => { if (root.vm) root.vm.openExternalUrl(url) }
                                    }
                                }
                            }
                            Column {
                                width: root._colW
                                spacing: 10
                                visible: !root._narrow
                                Repeater {
                                    model: root._otherRight
                                    delegate: DownloadTermCard {
                                        required property var modelData
                                        name: modelData.name
                                        license: modelData.license
                                        sizeText: modelData.sizeText
                                        restrictions: modelData.restrictions
                                        restricted: modelData.restricted === true
                                        summary: modelData.summary
                                        method: modelData.method
                                        source: modelData.source
                                        links: modelData.links
                                        expanded: root._onlyOne
                                        onLinkActivated: (url) => { if (root.vm) root.vm.openExternalUrl(url) }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }

        // ---- confirmations (outside the scroll area) and the notice; empty in step 1 ----
        Item {
            id: agreeBox
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: footer.top
            anchors.leftMargin: 24
            anchors.rightMargin: 24
            height: root.step === 1 ? agreeCol.height : 0

            Column {
                id: agreeCol
                visible: root.step === 1
                width: parent.width
                spacing: 8
                topPadding: 10
                bottomPadding: 8
                // Side by side like the draft; stacked when narrow. Both take the taller height.
                readonly property bool _pair: root.hasRestrictedSelected && !root._narrow
                readonly property real _boxW: _pair ? (width - 10) / 2 : width
                readonly property real _boxH: _pair
                    ? Math.max(restrictedCard.implicitHeight, termsCard.implicitHeight) : 0

                InlineAlert {
                    width: parent.width
                    visible: root.dialogNotice !== ""
                    tone: "danger"
                    text: root.dialogNotice
                }
                Grid {
                width: parent.width
                columns: agreeCol._pair ? 2 : 1
                spacing: 10
                DownloadAgreeCard {
                    id: restrictedCard
                    objectName: "downloadRestrictedAgree"
                    width: agreeCol._boxW
                    height: agreeCol._pair ? agreeCol._boxH : implicitHeight
                    visible: root.hasRestrictedSelected
                    checked: root.restrictedOk
                    attention: root.attentionRestricted
                    text: qsTr("I confirm that I will use the %n restricted item(s) only as their licenses allow, and I will follow each limit.", "", root.restrictedCount)
                    onToggled: {
                        root.restrictedOk = !root.restrictedOk
                        root.attentionRestricted = false
                        if (root.restrictedOk)
                            burst.burstFrom(restrictedCard.boxItem, 8)
                    }
                }
                DownloadAgreeCard {
                    id: termsCard
                    objectName: "downloadTermsAgree"
                    width: agreeCol._boxW
                    height: agreeCol._pair ? agreeCol._boxH : implicitHeight
                    checked: root.termsOk
                    attention: root.attentionTerms
                    text: qsTr("I have read the terms of the %n selected item(s) and agree to follow each one.", "", root.selectedCount)
                    onToggled: {
                        root.termsOk = !root.termsOk
                        root.attentionTerms = false
                        if (root.termsOk)
                            burst.burstFrom(termsCard.boxItem, 8)
                    }
                }
                }
            }
        }

        // ---- footer ----
        Item {
            id: footer
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            height: 60

            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 24
                anchors.rightMargin: 24
                anchors.topMargin: 12
                anchors.bottomMargin: 18
                spacing: 8

                Button {
                    objectName: "downloadBackButton"
                    visible: root.step === 1 && !root._single
                    variant: "ghost"
                    size: "sm"
                    text: qsTr("Back")
                    onClicked: root._goStep(0)
                }
                // Step 1: "N selected" and the size; step 2: the size only.
                Row {
                    Layout.fillWidth: true
                    spacing: 8
                    Text {
                        visible: root.step === 0
                        anchors.verticalCenter: parent.verticalCenter
                        text: qsTr("%n selected", "", root.selectedCount)
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                        font.weight: Font.DemiBold
                    }
                    Text {
                        width: Math.max(0, parent.width - x - 8)
                        anchors.verticalCenter: parent.verticalCenter
                        elide: Text.ElideRight
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                        text: root.sizeLabel
                        font.features: { "tnum": 1 }
                    }
                }
                Button {
                    objectName: "downloadSelectAllButton"
                    visible: root.step === 0 && !root._single
                    variant: "ghost"
                    size: "sm"
                    text: root.allFull ? qsTr("Clear all") : qsTr("Select all missing")
                    onClicked: root._setGroup("all")
                }
                Button {
                    objectName: "downloadCancelButton"
                    variant: "secondary"
                    size: "sm"
                    text: qsTr("Cancel")
                    onClicked: root._close()
                }
                Button {
                    id: nextButton
                    objectName: "downloadNextButton"
                    visible: root.step === 0
                    variant: "primary"
                    size: "sm"
                    blocked: root.selectedCount === 0
                    text: root.selectedCount > 0 ? qsTr("Next") : qsTr("Select an item first")
                    onClicked: {
                        if (root.selectedCount > 0)
                            root._goStep(1)
                    }
                }
                Button {
                    id: agreeButton
                    objectName: "downloadAgreeButton"
                    visible: root.step === 1
                    variant: "primary"
                    size: "sm"
                    blocked: !root.agreeReady
                    icon: root.agreeReady ? "download" : ""
                    text: qsTr("Agree and download %n item(s)", "", root.selectedCount)
                    onClicked: root._agree()
                }
            }
        }
    }

    // Tab after the last control lands here and goes to the first one.
    Item {
        objectName: "downloadFocusFenceEnd"
        activeFocusOnTab: root.shown
        onActiveFocusChanged: {
            if (activeFocus)
                root._focusEdge(true)
        }
    }

    // Stagger, flip and burst timing lives in one small scheduler; every job checks its step.
    Timer {
        id: jobTimer
        interval: 16
        repeat: true
        running: root._jobs.length > 0
        onTriggered: root._runJobs()
    }

    // Particles from selected cards and from the agree button (page-level, above the cards).
    ScatterBurst {
        id: burst
        anchors.fill: panel
    }

    // Step slide: the entering step moves 16 px in from its side (through its Translate) and fades in.
    ParallelAnimation {
        id: slideAnim
        NumberAnimation {
            id: slideX
            property: "x"
            to: 0
            duration: Theme.dur(Theme.motion.page)
            easing.type: Easing.Bezier
            easing.bezierCurve: Theme.easing.decelerate
        }
        NumberAnimation {
            id: slideFade
            property: "opacity"
            from: 0
            to: 1
            duration: Theme.fade(Theme.motion.page)
            easing.type: Easing.Bezier
            easing.bezierCurve: Theme.easing.decelerate
        }
    }

    // ------------------------------------------------------------------
    // Snapshot, selection and steps
    // ------------------------------------------------------------------
    function _openSnapshot() {
        const all = root.vm ? root.vm.downloadDialogItems : []
        _cancelJobs()
        _single = root.vm ? root.vm.downloadDialogSingle === true : false
        _items = all
        const sel = ({})
        if (_single && all.length === 1)
            sel[all[0].key] = true
        selected = sel
        // Equal content does not reset a Repeater, so cards from the last opening would stay, still
        // flipped. Empty the models first: every opening starts with fresh, unselected cards.
        _modelCards = []
        _libraryCards = []
        _cardRefs = ({})
        _modelCards = all.filter((it) => it.group === "model")
        _libraryCards = all.filter((it) => it.group === "library")
        _buildTermModels()
        _resetConfirm()
        dialogNotice = ""
        step = _single ? 1 : 0
        pickFlick.contentY = 0
        termsFlick.contentY = 0
        _refreshSelection()
        panel.forceActiveFocus()
    }

    // Step 2 lists the selected items only, split into two columns per section (restricted first).
    function _buildTermModels() {
        const chosen = _items.filter((it) => selected[it.key] === true)
        _onlyOne = chosen.length === 1
        const restricted = chosen.filter((it) => it.restricted === true)
        const other = chosen.filter((it) => it.restricted !== true)
        _restrictedAll = restricted
        _otherAll = other
        _restrictedLeft = restricted.filter((it, i) => i % 2 === 0)
        _restrictedRight = restricted.filter((it, i) => i % 2 === 1)
        _otherLeft = other.filter((it, i) => i % 2 === 0)
        _otherRight = other.filter((it, i) => i % 2 === 1)
    }

    function _closeNow() {
        _cancelJobs()
        burst.clear()
        _agreeing = false
        if (root.returnItem && root.returnItem.forceActiveFocus)
            root.returnItem.forceActiveFocus()
    }

    function _close() {
        if (root.vm)
            root.vm.closeDownloadDialog()
    }

    function _resetConfirm() {
        restrictedOk = false
        termsOk = false
        attentionRestricted = false
        attentionTerms = false
    }

    function _keys() {
        return _items.filter((it) => selected[it.key] === true).map((it) => it.key)
    }

    function _groupFull(group) {
        const list = _items.filter((it) => group === "all" || it.group === group)
        return list.length > 0 && list.every((it) => selected[it.key] === true)
    }

    function _refreshSelection() {
        const keys = _keys()
        selectedCount = keys.length
        sizeLabel = root.vm ? root.vm.downloadSizeText(keys) : ""
        let restricted = 0
        for (const it of _items) {
            if (selected[it.key] === true && it.restricted === true)
                restricted += 1
        }
        restrictedCount = restricted
        hasRestrictedSelected = restricted > 0
        modelFull = _groupFull("model")
        libraryFull = _groupFull("library")
        allFull = _groupFull("all")
    }

    function _toggleCard(card) {
        if (root.step !== 0)
            return
        const key = card.cardKey
        const on = selected[key] !== true
        selected[key] = on
        card.checked = on
        _resetConfirm()
        _refreshSelection()
        if (on) {
            _later(160, function () {
                const c = root._cardRefs[key]
                if (c && selected[key] === true && root.step === 0)
                    burst.burstFrom(c, 14)
            })
        }
    }

    // Select or clear every card of a group ("all" = every item). Cards flip on a 30 ms stagger,
    // at most eight steps; a card that is visible in the list bursts five particles when selected.
    function _setGroup(group) {
        const list = _items.filter((it) => group === "all" || it.group === group)
        const on = !list.every((it) => selected[it.key] === true)
        let k = 0
        for (const it of list) {
            if ((selected[it.key] === true) === on)
                continue
            const key = it.key
            selected[key] = on
            const delay = Math.min(k, 8) * Theme.dur(Theme.motion.stagger)
            k += 1
            _later(delay, function () {
                const c = root._cardRefs[key]
                if (c && (selected[key] === true) === on)
                    c.checked = on
            })
            if (on) {
                _later(delay + 160, function () {
                    const c = root._cardRefs[key]
                    if (c && selected[key] === true && root.step === 0 && root._inView(c))
                        burst.burstFrom(c, 5)
                })
            }
        }
        _resetConfirm()
        _refreshSelection()
    }

    function _inView(card) {
        if (!card.visible)
            return false
        const p = card.mapToItem(pickFlick, 0, 0)
        return p.y >= -20 && p.y + card.height <= pickFlick.height + 20
    }

    function _goStep(next) {
        if (next === root.step)
            return
        const forward = next > root.step
        _cancelJobs()
        // A step change drops pending stagger flips, so settle every card on its real state.
        for (const key in _cardRefs) {
            if (_cardRefs[key])
                _cardRefs[key].checked = selected[key] === true
        }
        burst.clear()
        _resetConfirm()
        dialogNotice = ""
        root.step = next
        pickFlick.contentY = 0
        termsFlick.contentY = 0
        if (next === 1)
            _buildTermModels()
        const enter = next === 0 ? pickFlick : termsFlick
        const shift = next === 0 ? pickShift : termsShift
        shift.x = forward ? 16 : -16
        enter.opacity = 0
        slideX.target = shift
        slideFade.target = enter
        slideAnim.restart()
    }

    function _agree() {
        if (!root.agreeReady) {
            root.attentionRestricted = root.hasRestrictedSelected && !root.restrictedOk
            root.attentionTerms = !root.termsOk
            if (root.attentionRestricted)
                restrictedCard.forceActiveFocus()
            else
                termsCard.forceActiveFocus()
            return
        }
        if (root._agreeing || !root.vm)
            return
        root._agreeing = true
        root.dialogNotice = ""
        const p = agreeButton.mapToGlobal(agreeButton.width / 2, agreeButton.height / 2)
        const ok = root.vm.agreeBatchDownload(root._keys(), root.restrictedOk, root.termsOk, p.x, p.y)
        root._agreeing = false
        // The view model closes the dialog on success. On failure it has set a notice; show it here,
        // because the top bar is hidden behind the scrim.
        if (!ok && root.shown && root.vm.notice !== "")
            root.dialogNotice = root.vm.notice
    }

    // Tab order: every focusable control that is shown inside the panel, in document order.
    function _focusables(item, out) {
        for (const c of item.children) {
            if (!c.visible || c.height === 0)
                continue
            if (c.activeFocusOnTab === true && c.enabled)
                out.push(c)
            _focusables(c, out)
        }
        return out
    }

    function _focusEdge(first) {
        const list = _focusables(panel, [])
        if (list.length > 0)
            list[first ? 0 : list.length - 1].forceActiveFocus()
    }

    function _reveal(item) {
        const flick = root.step === 0 ? pickFlick : termsFlick
        let p = item.parent
        while (p && p !== flick.contentItem)
            p = p.parent
        if (!p)
            return
        const top = item.mapToItem(flick.contentItem, 0, 0).y - 8
        const bottom = top + item.height + 16
        if (top < flick.contentY)
            flick.contentY = Math.max(0, top)
        else if (bottom > flick.contentY + flick.height)
            flick.contentY = Math.min(Math.max(0, flick.contentHeight - flick.height), bottom - flick.height)
    }

    // Jobs: run a function after a delay; cancelled jobs never run (stale step or closed dialog).
    function _later(ms, fn) {
        if (ms <= 0) {
            fn()
            return
        }
        const jobs = _jobs.slice()
        jobs.push({ at: Date.now() + ms, gen: _stepGen, run: fn })
        _jobs = jobs
    }

    function _runJobs() {
        const now = Date.now()
        const due = []
        const later = []
        for (const j of _jobs) {
            if (j.at <= now) due.push(j)
            else later.push(j)
        }
        _jobs = later
        for (const j of due) {
            if (j.gen === _stepGen)
                j.run()
        }
    }

    function _cancelJobs() {
        _stepGen += 1
        _jobs = []
    }
}
