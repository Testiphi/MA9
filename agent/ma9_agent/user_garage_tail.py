"""Opt-in terminal-layout observation for user scans; no model identity/OCR.

Uses the same 720p fixed UI controls visible in EX and RAW561: independent R
section marker plus new-vehicle icon/text. A single layout or repeated page is
never an endpoint: two distinct successful swipes must converge afterward.
"""
from __future__ import annotations
import base64, zlib
import cv2
import numpy as np
from .global_garage_screen import detect_card_boxes

TEMPLATE_SOURCE = {'source_png': 'MA9-evidence\\20261008-05EX-user-garage-package\\package\\MA9-preview\\debug\\global_garage_raw_evidence\\b2258b360d5647ef81cd6247b4275330\\segment-68\\96ea2bd5eba840d084e838e9f1bae361\\frame-004.png', 'sha256': 'a66be1e5adef741c5350047ec354887ca390f47d3b6114d78f0b13e776b9e95c', 'r_roi': [282, 408, 330, 457], 'placeholder_roi': [939, 486, 1027, 606], 'scope': 'fixed UI only, no vehicle/model names'}
R_TEMPLATE = np.frombuffer(zlib.decompress(base64.b64decode('eJw7+4oweP0aTLwG0ff/kwZGrvrTkzvQQOfU42//4lQ/wVARFSgpaThEtOz58g+7+m4DDPVKSirGIVveY1ffhU29krKy7Yz3/4hSD9Wk7HzwFz71WsZmZqamZiZGuqpKYB1q7a/wqU9adeDA3r37dy6pslcF8ZWVw6/iU9/55h8Y/PmxyQXsHmWLo/jU97yDCvy7kw0RMdn+F7d6pT64+udVEPVGa/8Qp74Gqn4NUer/v2iEqDdcjU99Pzw+nzUTY/4EuPqH5VD1G4jy7/9rSRD1pnv/4QnPuttvQeDNy1tlphCRgMv/8aj3b+wBga66ZENlsIBq6RN86hWVwQCcdsDAettPvOrRgH7VU+LTs5K2Q9c95DyJqR6cS6CuUdJPW/ESJQtjqreLjIuL9QInZUX1sKtoGR5TffWFBw/ubrMBh42SweqvhNR3vf3///+PUj0IL/ICIfU9IPX/jvhDQ6f1D371Sr3g9PBumj6Yq+K48zt+9ZD08/tChAqYr1XxgBj1/38stYXwHZchW4A7fd6NhfhAPekuUep/7LKBxJrevM/EqP/3NlMLIhJ77h8x+eXvPj+Ii7TLv2NR3w8tzyHhCQIveyEOUnH6jEX9Mg8DELBcBpf8dTHBHCzm8AmL+nMzukBg6k14hP77sn8KWGzKDyzqiQMjTf2KbaQBACON4Q0=')), dtype=np.uint8).reshape(49,48)
HINT_TEMPLATE = np.frombuffer(zlib.decompress(base64.b64decode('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')), dtype=np.uint8).reshape(120,88)

def layout(image):
    if image.shape != (720,1280,3):
        return {"candidate": False, "reason": "unsupported_geometry"}
    boxes = detect_card_boxes(image)
    full = [s for s in boxes if not s["clipped_left"] and not s["clipped_right"] and not s["geometry_uncertain"]]
    top = sorted([s["box"] for s in full if s["row"]==0])
    bottom = sorted([s["box"] for s in full if s["row"]==1])
    result = {"candidate": False, "top": top, "bottom": bottom}
    if not full:
        result["reason"]="no_complete_grid_cards"
        return result
    gray = cv2.cvtColor(image,cv2.COLOR_BGR2GRAY)
    rroi=[0,400,1280,464]
    hintroi=[0,225,1280,640]
    def score(template,roi):
        l,t,r,b=roi;patch=gray[t:b,l:r]
        if patch.shape[0]<template.shape[0] or patch.shape[1]<template.shape[1]:return -1.0,None
        _,v,_,pos=cv2.minMaxLoc(cv2.matchTemplate(patch,template,cv2.TM_CCOEFF_NORMED))
        return float(v),[l+pos[0],t+pos[1],template.shape[1],template.shape[0]]
    rscore,rbox=score(R_TEMPLATE,rroi);hscore,hbox=score(HINT_TEMPLATE,hintroi)
    result.update(r_marker_score=rscore,r_marker_box=rbox,placeholder_score=hscore,placeholder_box=hbox)
    _,_,stats,_=cv2.connectedComponentsWithStats((gray[400:464]>200).astype(np.uint8),8)
    result["different_section_marker_visible"]=bool(rscore<.98 and any(
        35<=w<=60 and 35<=h<=60 and abs(w-h)<=4 and area/(w*h)>=.5 for x,y,w,h,area in stats[1:]))
    grid=False
    if hscore>=.98:
        cx=hbox[0]+hbox[2]/2
        row=0 if 225<hbox[1] and hbox[1]+hbox[3]<423 else 1 if 441<hbox[1] and hbox[1]+hbox[3]<640 else None
        centers=[(s["row"],s["box"][0]+s["box"][2]/2,s["box"])for s in full]
        no_later_card=all(s["box"][0]+s["box"][2]/2<=cx+6 for s in boxes)
        vacant=not any(r==row and abs(c-cx)<=6 for r,c,_ in centers)
        if row==1:
            grid=bool(vacant and no_later_card and any(r==0 and abs(c-cx)<=6 for r,c,_ in centers))
        elif row==0:
            rightmost=max(c for _,c,_ in centers)
            last=[v for v in centers if abs(v[1]-rightmost)<=6]
            width=float(np.median([v[2][2]for v in last]))
            # Empty next column after a populated two-row column. Use its
            # measured card width; no fixed vehicle count or class pitch.
            gap=cx-width/2-max(v[2][0]+v[2][2]for v in last)
            grid=bool(vacant and no_later_card and {v[0]for v in last}=={0,1} and 0<=gap<=30)
        result.update(placeholder_grid_row=row,placeholder_is_last_empty_cell=grid)
    result["grid_candidate"]=grid
    result["candidate"]=bool(grid and rscore>=.98)
    result["reason"]="independent_R_and_terminal_placeholder_grid" if result["candidate"] else "required_terminal_controls_not_proven"
    return result


def convergence(before_image,before,after_image,after):
    if not before.get("candidate") or not after.get("candidate"):
        return {"passed":False,"reason":"layout_not_candidate"}
    a,b=before["top"]+before["bottom"],after["top"]+after["bottom"]
    if len(before["top"])!=len(after["top"]) or len(before["bottom"])!=len(after["bottom"]):
        return {"passed":False,"reason":"card_geometry_set_changed"}
    deltas=[max(abs(x-y)for x,y in zip(c,d))for c,d in zip(a,b)]
    # Rebound changes antialias/parallax in the artwork. Endpoint convergence
    # is the same independently decoded terminal controls at the same grid
    # positions, not a claim that whole-car pixels or model identity are fixed.
    controls=[max(abs(x-y)for x,y in zip(before["placeholder_box"],after["placeholder_box"]))]
    if before["r_marker_score"]>=.98 and after["r_marker_score"]>=.98:
        controls.append(max(abs(x-y)for x,y in zip(before["r_marker_box"],after["r_marker_box"])))
    passed=bool(max(deltas)<=6 and max(controls)<=6 and before["placeholder_score"]>=.98 and after["placeholder_score"]>=.98)
    return {"passed":passed,"card_box_deltas":deltas,"terminal_control_box_deltas":controls,
            "terminal_control_pixel_scores":[{k:m[k]for k in ("r_marker_score","placeholder_score")}for m in (before,after)],
            "scope":"terminal_UI_control_and_grid_convergence_not_model_identity"}


class TailObserver:
    def __init__(self):
        self.previous=None;self.receipts=set();self.streak=[];self.r_context=None
    def reset_motion(self):
        # A detour/resample cannot bridge two putative end-of-list swipes.
        self.previous = None
        self.streak = []
    def __call__(self,sample):
        images,frames=sample["images"],sample["pair"]["confirmation_frames"]
        current=layout(images[1]);first=layout(images[0]);receipt=sample.get("receipt")
        if current.get("different_section_marker_visible"):
            self.r_context=None;self.previous=None;self.streak=[]
        for measure,frame in zip((first,current),frames):
            if measure.get("r_marker_score",0)>=.98:
                self.r_context={k:frame.get(k)for k in ("session_id","request_id","native_job_id","frame_id")}
        if self.r_context:
            current["candidate"]=bool(current.get("grid_candidate"))
            first["candidate"]=bool(first.get("grid_candidate"))
            current["same_task_R_context"]=self.r_context
        result={"confirmed":False,"layout":current,"first_layout":first,
                "first_to_second_motion":convergence(images[0],first,images[1],current),
                "source_frames":[{k:f.get(k)for k in ("session_id","request_id","native_job_id","frame_id","capture_started_at","captured_at")}for f in frames]}
        if not current.get("candidate"):
            self.previous=None;self.streak=[]
            return result
        if receipt is None:
            # Revisited scope start is not a new action and never increments.
            if self.previous is None:self.previous=(images[1].copy(),current,result["source_frames"])
            return result
        job=receipt.get("native_job_id")
        if (receipt.get("result")!="succeeded" or type(job)is not int or job in self.receipts
                or type(receipt.get("completed_at"))not in(int,float)
                or any(f["capture_started_at"]<=receipt["completed_at"]for f in frames)
                or frames[0]["native_job_id"]==frames[1]["native_job_id"]):
            self.streak=[];result["reason"]="receipt_or_post_action_frames_not_proven";return result
        self.receipts.add(job)
        result["swipe_receipt"]={k:receipt.get(k)for k in ("native_job_id","result","submitted_at","completed_at")}
        if self.previous is not None:
            motion=convergence(self.previous[0],self.previous[1],images[1],current);result["post_swipe_convergence"]=motion
            if motion["passed"]:self.streak.append({"receipt":result["swipe_receipt"],"before_frames":self.previous[2],"after_frames":result["source_frames"],"motion":motion})
            else:self.streak=[]
        self.previous=(images[1].copy(),current,result["source_frames"])
        result["confirmed"]=len(self.streak)>=2
        result["successful_no_progress_actions"]=self.streak[-2:]
        result["reason"]="terminal_controls_and_two_successful_converged_swipes" if result["confirmed"]else "tail_candidate_awaiting_successful_convergence"
        return result
