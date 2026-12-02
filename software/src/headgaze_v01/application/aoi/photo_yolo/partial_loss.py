"""Shared YOLO26-seg training parts that ignore AOIs whose presence is unknown.

Only subclasses and replaceable loss callables are used; the installed
Ultralytics files are not changed. Every image has one state per class:

* COMPLETE: every object of the class is labelled, the rest is background.
* ABSENT:   the class is confirmed absent, so the whole image is background.
* UNKNOWN:  background is ignored. Objects that are still labelled (after
            augmentation removed another one) are trained as positives.

Worker process only: this module imports torch and Ultralytics at import time.
"""

from __future__ import annotations

from functools import partial

import torch
import torch.nn.functional as F
from ultralytics.data.dataset import YOLODataset
from ultralytics.utils.loss import E2ELoss, SegmentLoss26
from ultralytics.utils.tal import make_anchors

from headgaze_v01.application.aoi.photo_yolo.contracts import ABSENT, COMPLETE, UNKNOWN

STATES = (UNKNOWN, ABSENT, COMPLETE)
FORBIDDEN_AUGMENTATIONS = ("mosaic", "mixup", "cutmix", "copy_paste", "fliplr", "flipud")


# --------------------------------------------------------------------- loss


class PartialSegmentLoss26(SegmentLoss26):
    """SegmentLoss26 that ignores unknown classes; denominators are unchanged.

    ``disjoint[a, b]`` is True only when AOIs a and b are confirmed never to
    overlap. Then a labelled object of a is also known background for b.
    """

    def __init__(self, model, tal_topk=10, tal_topk2=None, disjoint=None):
        super().__init__(model, tal_topk, tal_topk2)
        if self.overlap:
            raise ValueError("overlap_mask must be False: merged masks cut holes into nested AOIs.")
        if self.class_weights is not None:
            raise ValueError("cls_pw class weights have not been checked with unknown AOIs.")
        if disjoint is None:
            disjoint = torch.zeros(self.nc, self.nc, dtype=torch.bool)
        disjoint = torch.as_tensor(disjoint, dtype=torch.bool)
        if disjoint.shape != (self.nc, self.nc) or not torch.equal(disjoint, disjoint.T):
            raise ValueError("disjoint must be a symmetric (nc, nc) matrix.")
        if disjoint.diagonal().any():
            raise ValueError("A class cannot be disjoint from itself.")
        self.disjoint = disjoint.to(self.device)
        self.weight_bce, self.weight_dice = self.bcedice_loss.weight_bce, self.bcedice_loss.weight_dice
        self._plain_bce = self.bce
        self.bce = self._class_bce
        self.bcedice_loss = self._semantic_loss
        self._anchor_known = self._pixel_known = self._pixel_target = None

    def loss(self, preds, batch):
        self._prepare(preds, batch)
        try:
            return super().loss(preds, batch)
        finally:
            self._anchor_known = self._pixel_known = self._pixel_target = None

    def _prepare(self, preds, batch):
        batch_size = preds["boxes"].shape[0]
        states = torch.as_tensor(batch["aoi_state"]).to(self.device)
        if states.shape != (batch_size, self.nc) or not all(
            int(value) in STATES for value in states.unique()
        ):
            raise ValueError("Every image needs one valid state per AOI.")
        masks = batch["masks"].to(self.device) > 0.5
        image_index = batch["batch_idx"].view(-1).long().to(self.device)
        classes = batch["cls"].view(-1).long().to(self.device)
        if not len(masks) == len(image_index) == len(classes):
            raise ValueError("Each labelled object needs its own mask.")

        height, width = masks.shape[-2:]
        target = torch.zeros(batch_size, self.nc, height, width, dtype=torch.bool, device=self.device)
        for mask, image, cls in zip(masks, image_index.tolist(), classes.tolist()):
            target[image, cls] |= mask
        labelled = torch.zeros(batch_size, self.nc, dtype=torch.bool, device=self.device)
        labelled[image_index, classes] = True
        if (labelled & (states == ABSENT)).any():
            raise ValueError("An AOI is marked absent but has a labelled object.")
        if (~labelled & (states == COMPLETE)).any():
            raise ValueError("An AOI is marked complete but has no labelled object.")

        # Known background inside labelled objects of confirmed disjoint AOIs.
        # (b, a, h, w) x (a, c) -> (b, c, h, w); a class never ignores its own mask.
        inside_other = torch.einsum("bahw,ac->bchw", target.float(), self.disjoint.float()) > 0
        inside_other &= ~target
        certain = (states != UNKNOWN)[:, :, None, None]
        self._pixel_target = target.float()
        self._pixel_known = (certain | target | inside_other).float()

        # Read the same rule at every anchor centre. Positive anchors of an
        # unknown class are added in _class_bce, once the assignment is known.
        points, strides = make_anchors(preds["feats"], self.stride, 0.5)
        image_h, image_w = (size * float(self.stride[0]) for size in preds["feats"][0].shape[2:])
        centres = points * strides
        columns = (centres[:, 0] * width / image_w).long().clamp(0, width - 1)
        rows = (centres[:, 1] * height / image_h).long().clamp(0, height - 1)
        at_anchor = inside_other[:, :, rows, columns].permute(0, 2, 1)
        self._anchor_known = at_anchor | (states != UNKNOWN)[:, None, :]

    def _class_bce(self, pred, target):
        known = self._anchor_known | (target > 0)
        return self._plain_bce(pred, target) * known.to(pred.dtype)

    def _semantic_loss(self, pred, _single_class_target):
        # The default target keeps one class per pixel, so it is rebuilt here.
        target, known = self._pixel_target, self._pixel_known
        if target.shape[-2:] != pred.shape[-2:]:
            target = F.interpolate(target, pred.shape[-2:], mode="nearest")
            known = F.interpolate(known, pred.shape[-2:], mode="nearest")
        target, known = target.to(pred.dtype), known.to(pred.dtype)
        # Same operations and order as BCEDiceLoss, so fully known images also
        # round the same way. The mean still divides by every element.
        bce = F.binary_cross_entropy_with_logits(pred, target, weight=known)
        probability = pred.sigmoid() * known
        shared = (probability * target).sum((2, 3))
        total = probability.sum((2, 3)) + (target * known).sum((2, 3))
        # A fully unknown channel gives (0 + 1) / (0 + 1), so its loss is 0.
        dice = (1.0 - (2.0 * shared + 1.0) / (total + 1.0)).mean(dim=1).mean()
        return self.weight_bce * bce + self.weight_dice * dice


def make_partial_criterion(model, disjoint=None) -> E2ELoss:
    """Both YOLO26 branches (one-to-many and one-to-one) use the partial loss."""
    return E2ELoss(model, loss_fn=partial(PartialSegmentLoss26, disjoint=disjoint))


# ------------------------------------------------------------------ dataset


def build_photo_dataset(img_path, *, imgsz: int, batch_size, hyp, data: dict, cache):
    """The one training dataset builder. ``cache="ram"`` keeps decoded images in memory."""
    return PartialYOLODataset(img_path=img_path, imgsz=imgsz, batch_size=batch_size, augment=True,
                              hyp=hyp, data=data, stride=32, pad=0.0, prefix="train: ", cache=cache)


def check_augmentations(hyp) -> None:
    active = [name for name in FORBIDDEN_AUGMENTATIONS if float(getattr(hyp, name, 0) or 0) > 0]
    if float(getattr(hyp, "multi_scale", 0) or 0) > 0:
        active.append("multi_scale")
    if getattr(hyp, "augmentations", None):
        active.append("augmentations")
    if active:
        raise ValueError(f"Not supported with unknown AOIs: {', '.join(active)}")
    if hyp.overlap_mask:
        raise ValueError("overlap_mask must be False.")


class PartialYOLODataset(YOLODataset):
    """Carries one state per image and AOI through augmentation and batching.

    ``data["aoi_records"]`` maps an image file name to
    ``{"state": [...], "objects": [count per class]}``.
    """

    def __init__(self, *args, data: dict, hyp, **kwargs):
        check_augmentations(hyp)  # stop before any image is read
        super().__init__(*args, data=data, hyp=hyp, task="segment", **kwargs)
        class_count, records = data["nc"], data["aoi_records"]
        self._records = []
        names = []
        for label in self.labels:
            name = label["im_file"].replace("\\", "/").rsplit("/", 1)[-1]
            names.append(name)
            if name not in records:
                raise ValueError(f"{name} has no AOI states.")
            state = [int(value) for value in records[name]["state"]]
            if len(state) != class_count or any(value not in STATES for value in state):
                raise ValueError(f"{name} needs one valid state per AOI.")
            # Ultralytics silently drops bad or duplicate label rows.
            loaded = self._count(label["cls"])
            if loaded != [int(value) for value in records[name]["objects"]]:
                raise ValueError(f"{name}: loaded objects {loaded} do not match its record.")
            for value, count in zip(state, loaded):
                if (value == ABSENT and count) or (value == COMPLETE and not count):
                    raise ValueError(f"{name}: state and labelled objects disagree.")
            self._records.append((state, loaded))
        if sorted(names) != sorted(records):  # it also drops unreadable images
            raise ValueError("Some images with AOI states were not loaded.")

    def _count(self, classes) -> list[int]:
        values = [int(value) for value in classes.reshape(-1)]
        return [values.count(index) for index in range(self.data["nc"])]

    def build_transforms(self, hyp=None):
        check_augmentations(hyp)  # also covers rebuilds such as close_mosaic()
        return super().build_transforms(hyp)

    def __getitem__(self, index):
        state, before = self._records[index]
        item = super().__getitem__(index)
        after = self._count(item["cls"])
        # A removed label can leave a visible sliver, so it is no longer certain.
        item["aoi_state"] = torch.tensor(
            [UNKNOWN if now < old else value for value, old, now in zip(state, before, after)]
        )
        return item

    @staticmethod
    def collate_fn(batch):
        result = YOLODataset.collate_fn(batch)
        result["aoi_state"] = torch.stack(list(result["aoi_state"]), 0)
        return result
