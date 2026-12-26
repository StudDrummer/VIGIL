# What "ready for a test home" means

A home is ready for the pilot when every line below is true. Each line says how it is checked.

## Safety (must all be true)
| Requirement | Target | How it is checked |
|---|---|---|
| Falls detected (lab, day light) | at least 90% of staged falls alerted within 30 s | tests/fall_lab.py day run, scores in the lab tarball |
| Falls detected (lab, night / IR) | at least 85% | fall_lab.py night run |
| False fall alerts | at most 1 per home per week | Alerts > outcomes (marked false alarm), weekly_numbers.py |
| Camera offline noticed | push and email within 5 minutes | unplug test; gateway watchdog (OFFLINE_AFTER_S) |
| Box recovers by itself | back online within 15 min after power or Wi-Fi loss, no touch | power-cut and router-off test; preflight READY TO SHIP |
| Right person named | at least 90% of a day's minutes on the right person | tests/identity_lab.py |

## Setup (a family does it alone)
| Requirement | Target | How it is checked |
|---|---|---|
| Box + camera setup | under 15 minutes, no SSH, no computer | a person who has never seen it, timed |
| Box travels pre-set | destination Wi-Fi saved before it leaves (Save a Wi-Fi for later) | preflight shows 2+ saved Wi-Fi |
| Power | official 5 V 2.5 A supply | preflight "power supply fine" |
| Help from home | Tailscale up, key expiry off | preflight |
| A stolen box is worth nothing | tagged in Tailscale, SSH by key only, docs/SECURITY.md part 2 done | preflight; relay/walled_off.sh says WALLED OFF |

## App
| Requirement | Target | How it is checked |
|---|---|---|
| Crashes | zero open crash issues on the current build for 3 days | `vigilctl issues`, daily digest |
| Watch metrics | update within 1 minute of opening the app | Today screen after opening |
| Camera switch | today's numbers show at once | switch with the picker |
| Accessibility | usable at the largest text size and with VoiceOver | manual pass, both settings |

## Every day during the pilot (automatic)
- 8 am digest email: every camera and box, problems first, open app/server issues ranked by people.
- Triage agent: the top new crash gets a failing test and a drafted fix on an ai-fix/ branch.
- Nothing ships to the homes without "ship it".
