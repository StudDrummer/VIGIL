# Security: what a stolen box can and cannot do

A VIGIL box is a small computer that sits in someone else's home. Assume that one day a stranger holds it, takes
the memory card out and reads everything on it. A Raspberry Pi 3 cannot hide what is on its card, so nothing on the
card may be worth much. That is the rule every line below serves.

## 1. What is on the card, and what it is worth

| On the box | What a thief could do with it | What stops more |
|---|---|---|
| Its camera's stream password and encryption key | Send false video, or false status, for that one camera. Watching video through VIGIL needs an account | It can only publish to its own camera (OWN_VIDEO_ONLY_V1). `lost-box` cancels both |
| The stream keys of cameras it carries for the same home | The same, for those cameras | `lost-box` cancels them too |
| The box's own key (BOX_KEY_V1) | Pass for this box until it is cut off | A copy of the settings alone, without this key, is refused and you get an email |
| The setup code, also printed on the card | Join the box's own setup Wi-Fi, and sign in to that Tapo camera from inside the home's Wi-Fi | It opens a VIGIL account only once, for the first owner (SINGLE_USE_CODE_V1) |
| The home's Wi-Fi name and password | Join that Wi-Fi if standing near the home | The family changes the Wi-Fi password |
| Its Tailscale sign-in | Nothing, once the box is tagged (part 2). **Before that: try to reach your Mac, the Jetson and the cloud** | The tag, and removing the box from Tailscale |
| VIGIL's code | Read it. It is public anyway | It holds no keys (tools/check_secrets.sh checks every push) |

Not on the box: any account or password, any other home's keys, any video, any health history, the admin login.

## 2. Wall the boxes off in Tailscale (done 2026-12-26 for home01 and home02; every new box needs step 2)

A box that joined Tailscale as you counts as one of your own computers. A tag takes your name off it.

1. Open https://login.tailscale.com/admin/acls/file. **Copy what is there into a note first**, so you can put it back.
   If it has rules you added yourself, stop and merge by hand. If it is the standard file, replace it with:

   ```json
   {
     "tagOwners": {"tag:vigil-box": ["autogroup:admin"]},
     "grants": [
       {"src": ["autogroup:member"], "dst": ["*"], "ip": ["*"]}
     ],
     "ssh": [
       {"action": "check", "src": ["autogroup:member"], "dst": ["autogroup:self"], "users": ["autogroup:nonroot", "root"]},
       {"action": "check", "src": ["autogroup:member"], "dst": ["tag:vigil-box"], "users": ["autogroup:nonroot", "root"]}
     ]
   }
   ```

   Your computers can still reach everything, boxes included. A box is not a member, so no rule lets it start a
   connection to anything.
2. Open https://login.tailscale.com/admin/machines. For each box (`vigil-home01`, or `vigil-relay-home03` on newer ones): the three dots, **Edit ACL tags**,
   `tag:vigil-box`, Save. **Only the boxes.** Never tag the Mac, the Jetson or the cloud server: the cloud talks to
   the Jetson as you, and tagging either one would cut the home camera off.
3. Check it from a box: `bash /opt/vigil-src/relay/walled_off.sh` must say **WALLED OFF**. Then open the home camera in the app.
4. Settings, Keys: revoke any reusable auth key. For a new box make one that is single use, with the tag `vigil-box`.

## 3. A box is stolen or missing

On the cloud server:

```
cd ~/VIGIL/cloud && python3 vigilctl.py lost-box home02
```

The stream keys, encryption keys, setup code and box key stop working at once. The family's accounts and history stay.
It prints what is left to do by hand: remove the box in Tailscale, change the home's Wi-Fi password and the Tapo
camera account's password.

The same box with a new memory card is not lost: `python3 vigilctl.py reset-box home02`. A card for a new family:
`python3 vigilctl.py release home02`.

## 4. People

- The first person to type the card's code is the owner. After that it opens nothing.
- Everyone else needs an invite an owner made in the app: one person, three days, can be cancelled. It stops
  working if the person who made it is removed.
- Someone removed cannot come back with a code they remember, and loses a live picture that is open within seconds.
- Every admin sign-in sends that admin an email.

## 5. The box on someone else's Wi-Fi

`sudo bash /opt/vigil-src/relay/lock_ssh.sh` turns off signing in with a password over the network. Do it before a box
goes to a care home. `preflight.sh` warns if it is not done, and if the box is not tagged.

## 6. What is still open, honestly

- **The owner's GitHub account is the master key.** Every box and the cloud run what is on `stable`. Two-step sign-in on GitHub
  matters more than anything in this file. Updates are not signed yet.
- The VIGIL admin account has a password and a sign-in email, not yet a second step.
- Until a missing box is cut off, its holder can invent or hide falls for that one camera. A silent camera is reported offline.
- If the network blocks encrypted video, a box falls back to RTMP, which is not encrypted (cloud/README.md has the switch).
- /internal/push shares the gateway's threads with live video.
- Nobody outside has tested this. Before paying customers, have someone independent try.
