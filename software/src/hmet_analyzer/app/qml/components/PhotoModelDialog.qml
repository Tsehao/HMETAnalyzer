import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as Basic
import Theme

// Photo-model dialog for the AOI page (check before mapping). Phases come from AoiDefineViewModel:
//   confirm (train?), training, review_building, review (check images), preview_failed,
//   failed (training), check_failed. Esc closes only when the ViewModel says it may (photoCanClose);
//   an enlarged check image closes first.
Dialog {
    id: root

    // AoiDefineViewModel (photoPhase, photoRows, ...). Only the page owns the phase.
    property var vm: null
    readonly property string phase: vm ? vm.photoPhase : ""
    readonly property real maxBodyHeight: 380
    // Index of the enlarged check image, -1 when none is shown.
    property int enlargedIndex: -1
    readonly property int imageCount: vm ? vm.photoImages.length : 0
    readonly property bool canClose: vm ? vm.photoCanClose : false

    objectName: "photoModelDialog"
    dialogWidth: 640
    title: phase === "training" ? qsTr("Training the photo model")
         : phase === "review_building" ? qsTr("Preparing the check images")
         : phase === "review" ? qsTr("Check the photo model")
         : phase === "preview_failed" ? qsTr("Check images not available")
         : phase === "failed" ? qsTr("Photo model training failed")
         : phase === "check_failed" ? qsTr("Photo model check failed")
         : qsTr("Train the photo model")

    // Esc: an enlarged image closes first; then the dialog closes only where the ViewModel allows it.
    closePolicy: (canClose && enlargedIndex < 0) ? Basic.Popup.CloseOnEscape : Basic.Popup.NoAutoClose

    // Open and close follow the phase; the ViewModel clears the phase on every path that ends the dialog.
    readonly property bool wanted: vm ? vm.photoDialogOpen : false
    // The view model also closes the dialog after a finished run: no shrink back to the button.
    returnToOrigin: false
    onWantedChanged: {
        if (wanted && !visible)
            open()
        else if (!wanted && visible)
            close()
    }
    onOpened: enlargedIndex = -1
    // Keys go to the dialog (Esc, arrows) once it is shown; the enlarged image takes them while it is open.
    onVisibleChanged: if (visible && enlargedIndex < 0) forceActiveFocus()
    onRejected: {
        if (vm && vm.photoDialogOpen && vm.photoCanClose)
            vm.photoCloseDialog()
    }
    onPhaseChanged: enlargedIndex = -1

    Connections {
        target: root.vm
        ignoreUnknownSignals: true
        function onPhotoImagesChanged() { root.enlargedIndex = -1 }
    }

    function reasonText() {
        if (!vm) return ""
        if (vm.photoReason === "photos_changed") return qsTr("Photos or masks changed since the model was trained.")
        if (vm.photoReason === "new_aois") return qsTr("Some AOIs are new and have no trained model yet.")
        return qsTr("The photo model has never been trained for these AOIs.")
    }

    function stateText(state) {
        if (state === "STALE") return qsTr("Photos changed")
        if (state === "NEEDS_REVIEW") return qsTr("Waiting for your check")
        return qsTr("Not trained yet")
    }

    function stepEnlarged(delta) {
        if (imageCount < 1 || enlargedIndex < 0) return
        enlargedIndex = (enlargedIndex + delta + imageCount) % imageCount
    }

    // Body area: the scrollable column, and above it the enlarged check image when one is open.
    Item {
        id: bodyArea

        width: root.dialogWidth - 48
        height: root.enlargedIndex >= 0
                ? Math.max(300, Math.min(root.height - 150, 540))
                : Math.min(bodyCol.implicitHeight, root.maxBodyHeight)

        Flickable {
            id: body

            anchors.fill: parent
            contentWidth: width
            contentHeight: bodyCol.implicitHeight
            clip: true
            boundsBehavior: Flickable.StopAtBounds

            Basic.ScrollBar.vertical: Basic.ScrollBar {
                policy: body.contentHeight > body.height ? Basic.ScrollBar.AlwaysOn : Basic.ScrollBar.AlwaysOff
            }

            Column {
                id: bodyCol

                width: body.width - 14  // room for the scroll bar
                spacing: Theme.sp3

                // ---- confirm
                Column {
                    width: parent.width
                    spacing: Theme.sp3
                    visible: root.phase === "confirm"

                    Text {
                        width: parent.width
                        text: root.reasonText()
                        wrapMode: Text.WordWrap
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                        color: Theme.textPrimary
                    }

                    Repeater {
                        model: root.vm ? root.vm.photoRows : []

                        delegate: RowLayout {
                            required property var modelData
                            width: bodyCol.width
                            spacing: Theme.sp2

                            Rectangle {
                                Layout.preferredWidth: 10
                                Layout.preferredHeight: 10
                                radius: height / 2
                                color: modelData.color
                            }
                            Text {
                                Layout.fillWidth: true
                                text: modelData.name
                                elide: Text.ElideRight
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsLabel
                                color: Theme.textPrimary
                            }
                            Text {
                                text: qsTr("%1 photos").arg(modelData.photo_count)
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsCaption
                                color: Theme.textSecondary
                            }
                            Text {
                                text: root.stateText(modelData.state)
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsCaption
                                color: Theme.textMuted
                            }
                        }
                    }

                    Text {
                        width: parent.width
                        text: qsTr("Total photos to train: %1").arg(root.vm ? root.vm.photoTotalPhotos : 0)
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                        color: Theme.textSecondary
                    }
                    Text {
                        width: parent.width
                        text: qsTr("About %1–%2 minutes on a GPU like the RTX 3070 Ti; much longer without a GPU.")
                            .arg(root.vm ? root.vm.photoMinutesMin : 1)
                            .arg(root.vm ? root.vm.photoMinutesMax : 1)
                        wrapMode: Text.WordWrap
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                        color: Theme.textSecondary
                    }
                    Text {
                        width: parent.width
                        text: qsTr("All enabled photo AOIs are trained together, not only the ones listed above.")
                        wrapMode: Text.WordWrap
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                        color: Theme.textMuted
                    }

                    Checkbox {
                        visible: root.vm ? root.vm.photoOverlapVisible : false
                        text: qsTr("These AOIs never overlap")
                        checked: root.vm ? root.vm.photoOverlapChecked : true
                        enabled: !(root.vm && root.vm.photoBusy)
                        onToggled: (value) => root.vm.setPhotoOverlapChecked(value)
                    }
                    Text {
                        visible: root.vm ? root.vm.photoOverlapVisible : false
                        width: parent.width
                        text: qsTr("Turn this off if one AOI can cover or lie inside another.")
                        wrapMode: Text.WordWrap
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                        color: Theme.textMuted
                    }
                    Text {
                        visible: root.vm ? root.vm.photoSkipOffered : false
                        width: parent.width
                        text: qsTr("Skipped AOIs are not mapped with the photo model: %1").arg(root.vm ? root.vm.photoSkipNames : "")
                        wrapMode: Text.WordWrap
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                        color: Theme.textSecondary
                    }
                }

                // ---- training and check-image building: one progress section, loaded only while it is shown
                Loader {
                    width: parent.width
                    active: root.phase === "training" || root.phase === "review_building"
                    visible: active
                    sourceComponent: Column {
                        width: parent ? parent.width : 0
                        spacing: Theme.sp3

                        ProgressBar {
                            width: parent.width
                            height: 8
                            value: root.vm ? root.vm.photoProgress : 0
                            indeterminate: value <= 0
                        }
                        Text {
                            width: parent.width
                            text: root.vm ? root.vm.photoStage : ""
                            wrapMode: Text.WordWrap
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsLabel
                            color: Theme.textSecondary
                        }
                    }
                }

                // ---- review
                Column {
                    width: parent.width
                    spacing: Theme.sp3
                    visible: root.phase === "review"

                    Text {
                        width: parent.width
                        text: qsTr("Check for missed objects and wrong matches, for example cars marked as a mirror. This is not an accuracy result.")
                        wrapMode: Text.WordWrap
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                        color: Theme.textSecondary
                    }

                    Repeater {
                        model: root.vm ? root.vm.photoReviewRows : []

                        delegate: RowLayout {
                            required property var modelData
                            width: bodyCol.width
                            spacing: Theme.sp2

                            Rectangle {
                                Layout.preferredWidth: 10
                                Layout.preferredHeight: 10
                                Layout.alignment: Qt.AlignTop
                                Layout.topMargin: 5
                                radius: height / 2
                                color: modelData.color
                            }
                            Column {
                                Layout.fillWidth: true
                                spacing: 2
                                Text {
                                    width: parent.width
                                    text: modelData.name
                                    wrapMode: Text.WordWrap
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fsLabel
                                    color: Theme.textPrimary
                                }
                                Text {
                                    width: parent.width
                                    text: qsTr("Found in %1 of %2 checked frames").arg(modelData.found).arg(root.vm ? root.vm.photoFramesChecked : 0)
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fsCaption
                                    color: Theme.textSecondary
                                }
                            }
                        }
                    }

                    Text {
                        width: parent.width
                        visible: root.imageCount > 0
                        text: qsTr("The model was run on %1 fixation frames. %2 of them are shown below as examples, chosen to include frames where each AOI was found.").arg(root.vm ? root.vm.photoFramesChecked : 0).arg(root.imageCount)
                        wrapMode: Text.WordWrap
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                        color: Theme.textSecondary
                    }

                    Grid {
                        width: parent.width
                        columns: 3
                        spacing: Theme.sp2

                        Repeater {
                            model: root.vm ? root.vm.photoImages : []

                            delegate: Rectangle {
                                required property var modelData
                                required property int index
                                width: (bodyCol.width - 2 * Theme.sp2) / 3
                                height: width * 0.6
                                color: Theme.bgCanvas
                                radius: Theme.rMd
                                clip: true

                                Image {
                                    anchors.fill: parent
                                    source: modelData.url
                                    asynchronous: true
                                    fillMode: Image.PreserveAspectFit
                                    sourceSize.width: 320
                                    sourceSize.height: 240
                                }
                                MouseArea {
                                    anchors.fill: parent
                                    onClicked: root.enlargedIndex = index
                                }
                            }
                        }
                    }
                }

                // ---- messages and hints of the error phases
                RowLayout {
                    width: parent.width
                    visible: root.vm && root.vm.photoMessage !== "" && root.phase !== "training"
                    spacing: 6

                    Icon {
                        Layout.alignment: Qt.AlignTop
                        Layout.topMargin: 2
                        name: "alert"
                        size: 14
                        color: Theme.danger
                    }
                    Text {
                        Layout.fillWidth: true
                        text: root.vm ? root.vm.photoMessage : ""
                        wrapMode: Text.WordWrap
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                        color: Theme.textPrimary
                    }
                }
                Text {
                    width: parent.width
                    visible: root.phase === "preview_failed"
                    text: qsTr("Training is not repeated. Retry the check images, discard the model, or close this window.")
                    wrapMode: Text.WordWrap
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                    color: Theme.textMuted
                }
                Text {
                    width: parent.width
                    visible: root.phase === "failed"
                    text: qsTr("Retry the training, or close this window. Nothing is started until you choose.")
                    wrapMode: Text.WordWrap
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                    color: Theme.textMuted
                }
                Text {
                    width: parent.width
                    visible: root.phase === "check_failed"
                    text: qsTr("Retry the check, or close this window. Nothing is started until you choose.")
                    wrapMode: Text.WordWrap
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                    color: Theme.textMuted
                }
                Text {
                    width: parent.width
                    visible: (root.phase === "failed" || root.phase === "check_failed") && root.vm && root.vm.photoSkipOffered
                    text: qsTr("Skip leaves these AOIs out of mapping: %1").arg(root.vm ? root.vm.photoSkipNames : "")
                    wrapMode: Text.WordWrap
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                    color: Theme.textSecondary
                }
            }
        }

        // Enlarged check image: covers the dialog body; the navigation sits under it.
        Rectangle {
            id: enlargeLayer

            anchors.fill: parent
            visible: root.enlargedIndex >= 0
            color: Theme.bgSurface
            z: 5
            focus: visible
            onVisibleChanged: if (visible) forceActiveFocus()
            Keys.onEscapePressed: root.enlargedIndex = -1
            Keys.onLeftPressed: root.stepEnlarged(-1)
            Keys.onRightPressed: root.stepEnlarged(1)

            Image {
                id: bigImage

                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.bottom: navRow.top
                anchors.margins: Theme.sp2
                source: root.enlargedIndex >= 0 && root.vm ? root.vm.photoImages[root.enlargedIndex].url : ""
                asynchronous: true
                fillMode: Image.PreserveAspectFit
                sourceSize.width: 1280
            }

            Row {
                id: navRow

                anchors.bottom: parent.bottom
                anchors.horizontalCenter: parent.horizontalCenter
                anchors.bottomMargin: Theme.sp2
                spacing: Theme.sp2

                Button {
                    text: qsTr("Close")
                    variant: "ghost"
                    size: "sm"
                    onClicked: root.enlargedIndex = -1
                }
                Button {
                    visible: root.imageCount > 1
                    text: qsTr("Previous")
                    variant: "secondary"
                    size: "sm"
                    onClicked: root.stepEnlarged(-1)
                }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    visible: root.imageCount > 1
                    text: qsTr("%1 / %2").arg(root.enlargedIndex + 1).arg(root.imageCount)
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                    color: Theme.textSecondary
                }
                Button {
                    visible: root.imageCount > 1
                    text: qsTr("Next")
                    variant: "secondary"
                    size: "sm"
                    onClicked: root.stepEnlarged(1)
                }
            }
        }
    }

    footerContent: [
        Button {
            visible: root.phase === "training"
            text: root.vm && root.vm.photoCancelling ? qsTr("Cancelling…") : qsTr("Cancel")
            variant: "ghost"
            size: "sm"
            enabled: !(root.vm && root.vm.photoCancelling)
            onClicked: root.vm.photoCancelTraining()
        },
        Button {
            visible: root.phase === "confirm"
            text: qsTr("Cancel")
            variant: "ghost"
            size: "sm"
            enabled: root.canClose
            onClicked: root.close()
        },
        Button {
            visible: root.phase === "confirm" && root.vm && root.vm.photoSkipOffered
            text: qsTr("Skip these AOIs")
            variant: "secondary"
            size: "sm"
            enabled: !(root.vm && root.vm.photoBusy)
            onClicked: root.vm.photoSkipAois()
        },
        Button {
            visible: root.phase === "confirm"
            text: qsTr("Train")
            variant: "primary"
            size: "sm"
            enabled: !(root.vm && root.vm.photoBusy)
            onClicked: root.vm.photoTrain()
        },
        Button {
            visible: root.phase === "review_building"
            text: qsTr("Close")
            variant: "ghost"
            size: "sm"
            enabled: root.canClose
            onClicked: root.close()
        },
        Button {
            visible: root.phase === "review" || root.phase === "preview_failed" || root.phase === "failed" || root.phase === "check_failed"
            text: qsTr("Close")
            variant: "ghost"
            size: "sm"
            enabled: root.canClose
            onClicked: root.close()
        },
        Button {
            visible: root.phase === "review" || root.phase === "preview_failed"
            text: qsTr("Discard")
            variant: "secondary"
            size: "sm"
            enabled: !(root.vm && root.vm.photoBusy)
            onClicked: root.vm.photoDiscardModel()
        },
        Button {
            visible: root.phase === "review"
            text: qsTr("Use this model")
            variant: "primary"
            size: "sm"
            enabled: !(root.vm && root.vm.photoBusy)
            onClicked: root.vm.photoUseModel()
        },
        Button {
            visible: root.phase === "preview_failed"
            text: qsTr("Retry preview")
            variant: "primary"
            size: "sm"
            enabled: !(root.vm && root.vm.photoBusy)
            onClicked: root.vm.photoRetryPreview()
        },
        Button {
            visible: (root.phase === "failed" || root.phase === "check_failed") && root.vm && root.vm.photoSkipOffered
            text: qsTr("Skip these AOIs")
            variant: "secondary"
            size: "sm"
            enabled: !(root.vm && root.vm.photoBusy)
            onClicked: root.vm.photoSkipAois()
        },
        Button {
            visible: root.phase === "failed"
            text: qsTr("Retry training")
            variant: "primary"
            size: "sm"
            enabled: !(root.vm && root.vm.photoBusy)
            onClicked: root.vm.photoRetryTraining()
        },
        Button {
            visible: root.phase === "check_failed"
            text: qsTr("Retry")
            variant: "primary"
            size: "sm"
            enabled: !(root.vm && root.vm.photoBusy)
            onClicked: root.vm.photoRetryCheck()
        }
    ]
}
