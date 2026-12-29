#!/usr/bin/env python3
# Copyright (C) 2026 Intel Corporation
#
# SPDX-License-Identifier: Apache-2.0

"""Provision the subscribers of the IMS in PyHSS through its REST API.

Reads subscribers.json, the same kind of ranges simapp gives the SD-Core: for each IMSI of a range
it creates the AUC, the subscriber and the IMS subscriber, after the APNs. It can be run again:
what already exists is kept (keys are not updated), what is missing is created.

Environment: PYHSS_URL, and optionally PROVISIONING_KEY (sent as the Provisioning-Key header) and
CONFIG (path of subscribers.json).
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor


class ProvisionError(Exception):
    pass


class Api:
    def __init__(self, base, key="", timeout=30):
        self.base = base.rstrip("/")
        self.key = key
        self.timeout = timeout

    def call(self, method, path, body=None):
        """Returns (status, JSON body or text); a connection failure is status 0."""
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if self.key:
            req.add_header("Provisioning-Key", self.key)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as res:
                status, raw = res.status, res.read()
        except urllib.error.HTTPError as err:
            status, raw = err.code, err.read()
        except (urllib.error.URLError, OSError) as err:
            return 0, str(err)
        text = raw.decode(errors="replace")
        try:
            return status, json.loads(text)
        except ValueError:
            return status, text


def find_id(body, key):
    """The id of an object in a response, which may be the object or a list of them."""
    if isinstance(body, list):
        body = body[0] if body else None
    if isinstance(body, dict) and body.get(key) is not None:
        return body[key]
    return None


def ensure(api, create_path, create_body, lookup_path, id_key):
    """Create an object, or find it when it exists. Returns (id, created).

    PyHSS answers a duplicate with a 400 and no more precise a signal, so a failed create is
    followed by a lookup: an error is only reported when the object is not there either.
    """
    status, body = api.call("PUT", create_path, create_body)
    found = find_id(body, id_key) if status == 200 else None
    if found is not None:
        return found, True
    lookup_status, existing = api.call("GET", lookup_path)
    found = find_id(existing, id_key) if lookup_status == 200 else None
    if found is not None:
        return found, False
    raise ProvisionError(
        f"PUT {create_path} -> {status} {body!r}; GET {lookup_path} -> {lookup_status} {existing!r}"
    )


def wait_for_api(api, timeout):
    deadline = time.monotonic() + timeout
    while True:
        status, _ = api.call("GET", "/apn/list?page=0&page_size=1")
        if status == 200:
            return
        if time.monotonic() > deadline:
            raise ProvisionError(f"PyHSS API at {api.base} not ready (last status {status})")
        time.sleep(3)


def list_apns(api):
    """name -> apn_id of every APN. APN names are not unique in PyHSS, so look before creating."""
    apns, page, size = {}, 0, 200
    while True:
        status, body = api.call("GET", f"/apn/list?page={page}&page_size={size}")
        if status != 200:
            raise ProvisionError(f"GET /apn/list -> {status} {body!r}")
        if isinstance(body, dict):
            body = next((v for v in body.values() if isinstance(v, list)), None)
        if not isinstance(body, list):
            raise ProvisionError(f"unexpected answer of /apn/list: {body!r}")
        for apn in body:
            apns.setdefault(apn.get("apn"), apn.get("apn_id"))
        if len(body) < size:
            return apns
        page += 1


def ensure_apns(api, wanted):
    ids = list_apns(api)
    for apn in wanted:
        name = apn["name"]
        if name in ids:
            print(f"APN {name}: exists, id {ids[name]}")
            continue
        status, body = api.call(
            "PUT",
            "/apn/",
            {"apn": name, "apn_ambr_dl": apn.get("ambrDl", 0), "apn_ambr_ul": apn.get("ambrUl", 0)},
        )
        apn_id = find_id(body, "apn_id") if status == 200 else None
        if apn_id is None:
            raise ProvisionError(f"PUT /apn/ for {name} -> {status} {body!r}")
        ids[name] = apn_id
        print(f"APN {name}: created, id {apn_id}")
    return ids


def expand(sub):
    """(imsi, msisdn) of every IMSI of a range; the MSISDN follows the IMSI one by one."""
    start, end = sub["imsiStart"], sub["imsiEnd"]
    width = len(start)
    first, last = int(start), int(end)
    if last < first or len(end) != width:
        raise ProvisionError(f"invalid IMSI range {start}-{end}")
    msisdn_start = str(sub["msisdnStart"])
    for offset in range(last - first + 1):
        yield str(first + offset).zfill(width), str(int(msisdn_start) + offset).zfill(len(msisdn_start))


def provision_one(api, cfg, apn_ids, sub, imsi, msisdn):
    domain = cfg["imsDomain"]
    auc_id, auc_new = ensure(
        api,
        "/auc/",
        {"ki": sub["key"], "opc": sub["opc"], "amf": sub.get("amf", "8000"), "sqn": sub.get("sqn", 0), "imsi": imsi},
        f"/auc/imsi/{imsi}",
        "auc_id",
    )
    names = cfg.get("apnList") or [a["name"] for a in cfg["apns"]]
    _, sub_new = ensure(
        api,
        "/subscriber/",
        {
            "imsi": imsi,
            "enabled": True,
            "auc_id": auc_id,
            "default_apn": apn_ids[cfg["defaultApn"]],
            "apn_list": ",".join(str(apn_ids[n]) for n in names),
            "msisdn": msisdn,
            "ue_ambr_dl": 0,
            "ue_ambr_ul": 0,
        },
        f"/subscriber/imsi/{imsi}",
        "subscriber_id",
    )
    _, ims_new = ensure(
        api,
        "/ims_subscriber/",
        {
            "imsi": imsi,
            "msisdn": msisdn,
            "msisdn_list": f"[{msisdn}]",
            "ifc_path": "default_ifc.xml",
            "scscf": f"sip:scscf.{domain}:{cfg.get('scscfPort', 6060)}",
            "scscf_peer": f"scscf.{domain}",
            "scscf_realm": domain,
        },
        f"/ims_subscriber/ims_subscriber_imsi/{imsi}",
        "ims_subscriber_id",
    )
    return auc_new or sub_new or ims_new


def main():
    with open(os.environ.get("CONFIG", "/config/subscribers.json")) as f:
        cfg = json.load(f)
    api = Api(os.environ["PYHSS_URL"], os.environ.get("PROVISIONING_KEY", ""))
    wait_for_api(api, cfg.get("waitSeconds", 300))
    apn_ids = ensure_apns(api, cfg["apns"])
    if cfg["defaultApn"] not in apn_ids:
        raise ProvisionError(f"defaultApn {cfg['defaultApn']} is not one of the APNs")

    todo = [(sub, imsi, msisdn) for sub in cfg["subscribers"] for imsi, msisdn in expand(sub)]
    created, failed = 0, []

    def run(item):
        sub, imsi, msisdn = item
        try:
            return imsi, provision_one(api, cfg, apn_ids, sub, imsi, msisdn), None
        except ProvisionError as err:
            return imsi, False, str(err)

    with ThreadPoolExecutor(max_workers=max(1, cfg.get("workers", 1))) as pool:
        for imsi, was_created, err in pool.map(run, todo):
            if err:
                failed.append(imsi)
                print(f"IMSI {imsi}: FAILED: {err}", file=sys.stderr)
            elif was_created:
                created += 1
    print(f"{len(todo)} subscribers: {created} created or completed, {len(todo) - created - len(failed)} already there, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ProvisionError as err:
        print(f"FAILED: {err}", file=sys.stderr)
        sys.exit(1)
