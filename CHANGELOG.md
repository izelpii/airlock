# Changelog

Airlock Photos releases, newest first: one line each, with the date and what
the release brought. Every public release is a commit and a tag here
(`git show v6.4.1`); a running instance reports its own version at
`GET /api/version` and beside the logo.

Version numbers: the **minor** advances when Airlock gains a capability it did
not have, the **patch** with a fix or any other change to what it does, and the
**major** when enough has accumulated that it is a different product. A
**fourth number** (`6.5.4.1`) marks a change that alters nothing Airlock does,
such as added documentation; it counts from the release it sits on.


## 6.19

- **v6.19.4** (2026-12-06) — Tests use generic names and addresses
- **v6.19.3** (2026-12-06) — Similar people: each face links to its photo
- **v6.19.2** (2026-12-06) — Identify people: each face links to its photo
- **v6.19.1** (2026-12-06) — Identify people: Candidates and AI tags as tabs
- **v6.19.0** (2026-12-06) — Similar people: a second look at faces that could be either of two people

## 6.18

- **v6.18.0** (2026-12-05) — AI face tags: the model's best guesses, kept apart from yours

## 6.17

- **v6.17.10** (2026-12-04) — Workflows: the queue on the left, Pipeline and Executions tabs
- **v6.17.9** (2026-12-04) — The Map's event links open in a new tab
- **v6.17.8** (2026-12-04) — Album cards' Transfer and Mass transfer open the Transfers tabs
- **v6.17.7** (2026-12-04) — Sending moves to the Transfers page
- **v6.17.6** (2026-12-04) — Re-rank's per-photo step reads only rows that can win
- **v6.17.5** (2026-12-04) — Match Faces no longer locks the catalog while it deduplicates
- **v6.17.4** (2026-12-04) — A busy catalog no longer freezes a wormhole transfer
- **v6.17.3** (2026-12-03) — Transfers page: history on the left, tabs on the right
- **v6.17.2** (2026-12-03) — Photos moved away can be moved back
- **v6.17.1** (2026-12-03) — A filter is enough to search
- **v6.17.0** (2026-12-02) — Search by the day photos were added

## 6.16

- **v6.16.2** (2026-12-02) — Naming a face no longer fails while Identify people catches up
- **v6.16.1** (2026-12-02) — Reverse image search can be turned on for an existing catalog
- **v6.16.0** (2026-12-02) — Event page in two columns; add an event or a video to an album

## 6.15

- **v6.15.0** (2026-12-02) — Add a photo to an album from Photos

## 6.14

- **v6.14.0** (2026-12-02) — Make an album from a saved search

## 6.13

- **v6.13.12** (2026-12-02) — Saved search, pet, person and location cards in the shared style; Upload is an icon
- **v6.13.11** (2026-12-02) — User and event cards in the shared card style
- **v6.13.10** (2026-12-02) — Catalog and deployment cards in the album cards' style
- **v6.13.9** (2026-12-02) — Cleaner album cards, one colour for every album
- **v6.13.8** (2026-12-02) — Large pages no longer stall for five seconds
- **v6.13.7** (2026-12-01) — Photos opens in about a second, not six
- **v6.13.6** (2026-12-01) — Cleaning after a move is ~15× faster, shows its progress, and survives a restart
- **v6.13.5** (2026-11-30) — A drive that drops off mid-clean leaves nothing behind unseen
- **v6.13.4** (2026-11-30) — Moving photos out of a large catalog no longer stalls
- **v6.13.3** (2026-11-30) — Compare page laid out like Album Details
- **v6.13.2** (2026-11-30) — Compare is a page
- **v6.13.1** (2026-11-29) — Compare is on the catalog card
- **v6.13.0** (2026-11-29) — Send an album to another catalog, and compare catalogs

## 6.12

- **v6.12.0** (2026-11-29) — Reverse image search

## 6.11

- **v6.11.1** (2026-11-29) — Every RAW format is imported as a photo
- **v6.11.0** (2026-11-29) — Upload photos and videos from the browser

## 6.10

- **v6.10.4** (2026-11-28) — Card bands are soft gradients
- **v6.10.3** (2026-11-28) — The thumbnail strip's scrollbar stays visible
- **v6.10.2** (2026-11-28) — A map marker lists its events
- **v6.10.1** (2026-11-28) — Card bands are a colour, not a picture
- **v6.10.0** (2026-11-17) — A photo or video can be marked "date is wrong"

## 6.9

- **v6.9.2** (2026-11-17) — Photos in folders named by date are dated by the folder
- **v6.9.1** (2026-11-12) — iPhone HDR videos play with the right colours on Apple TV
- **v6.9.0** (2026-11-11) — Galleries announce themselves to Airlock TV

## 6.8

- **v6.8.1** (2026-11-11) — The video migration leaves Live Photo clips alone
- **v6.8.0** (2026-11-11) — A player API for TV apps

## 6.7

- **v6.7.3** (2026-11-11) — Every published video plays; videos carry their length
- **v6.7.2** (2026-11-05) — Date changes rebuild events overnight; Photos finds re-dated photos
- **v6.7.1** (2026-11-05) — Re-rank no longer locks the catalog; scheduled backups run again
- **v6.7.0** (2026-11-05) — Saved searches get a tool panel; Change date

## 6.6

- **v6.6.3** (2026-10-28) — Faces keeps its working database, for any user
- **v6.6.2** (2026-10-28) — The transcode image builds in CI
- **v6.6.1** (2026-10-28) — The compose images build natively
- **v6.6.0.2** (2026-10-27) — The README's quick installation
- **v6.6.0.1** (2026-10-27) — The compose install spec, published
- **v6.6.0** (2026-10-27) — Install with Docker Compose

## 6.5

- **v6.5.8** (2026-10-27) — Smaller images
- **v6.5.7** (2026-10-27) — A gallery restart keeps visitors signed in
- **v6.5.6** (2026-10-27) — Places has a health check
- **v6.5.5.1** (2026-10-26) — An introduction for people new to Airlock
- **v6.5.5** (2026-10-26) — The catalog form names its Import Mode
- **v6.5.4.1** (2026-10-26) — The history before v4, in detail; a fourth version number
- **v6.5.4** (2026-10-26) — The history goes back to 2005
- **v6.5.3** (2026-10-26) — Copyright from 2005
- **v6.5.2** (2026-10-26) — The README has an Installation section
- **v6.5.1** (2026-10-26) — Installation guides; Cancel closes the Publish window
- **v6.5.0** (2026-10-25) — Received albums import themselves

## 6.4

- **v6.4.8** (2026-10-25) — Transcode starts on podman older than 3.2
- **v6.4.7** (2026-10-25) — A new Mac's install says what stops it
- **v6.4.6** (2026-10-25) — Native services pick a Python TensorFlow supports
- **v6.4.5** (2026-10-25) — Public documents brought up to date; the Shoebox names retired
- **v6.4.4** (2026-10-25) — The public kit covers family names and places
- **v6.4.3** (2026-10-25) — Maps start from a neutral place
- **v6.4.2** (2026-10-25) — Architecture brought up to date; a public release kit
- **v6.4.1** (2026-10-25) — "Licensed to" at the foot of the left panel
- **v6.4.0** (2026-10-25) — License notice

## 6.3

- **v6.3.3** (2026-10-25) — A screenshot at the top of the README
- **v6.3.2** (2026-10-24) — Backups drawn in the workflow diagram
- **v6.3.1** (2026-10-23) — Album transfers register as airlock.app
- **v6.3.0** (2026-10-23) — Mass transfer: one album to several people

## 6.2

- **v6.2.8** (2026-10-23) — Spec: sending an album to several people
- **v6.2.7** (2026-10-23) — License: no deriving with AI
- **v6.2.6** (2026-10-23) — Sending an album to someone without Airlock; versions before v4
- **v6.2.5** (2026-10-23) — Licensing audit brought up to date
- **v6.2.4** (2026-10-22) — Scheduled backups on the Workflows page
- **v6.2.3** (2026-10-22) — Tagging a face queues Match Faces by Appearance for 3 am
- **v6.2.2** (2026-10-22) — Publish to AWS on the deployment card
- **v6.2.1** (2026-10-22) — Card images cached for good
- **v6.2.0** (2026-10-21) — Publish a deployment to a server

## 6.1

- **v6.1.15** (2026-10-21) — Guide: publish an album to EC2
- **v6.1.14** (2026-10-21) — People photos no longer cut
- **v6.1.13** (2026-10-21) — People cards as wide as Pet cards
- **v6.1.12** (2026-10-21) — New card images show without a hard refresh
- **v6.1.11** (2026-10-21) — New card images and credits
- **v6.1.10** (2026-10-21) — Backups skip unchanged files on exFAT
- **v6.1.9** (2026-10-21) — Albums are made with tools
- **v6.1.8** (2026-10-20) — Unused images out of public/
- **v6.1.7** (2026-10-20) — Card bands: catalog, deployment, album
- **v6.1.6** (2026-10-20) — The 48x48 favicon
- **v6.1.5** (2026-10-20) — Favicon
- **v6.1.4** (2026-10-20) — Backups: stale locks cleared, and a card that shows it is working
- **v6.1.3** (2026-10-20) — Saving a search while a workflow runs; Run again adds to its own
- **v6.1.2** (2026-10-20) — Search: untick after Select all, and ranges
- **v6.1.1** (2026-10-20) — Photos cards: one button style
- **v6.1.0** (2026-10-20) — Basic photo editing

## 6.0

- **v6.0.1** (2026-10-19) — Search has its own menu
- **v6.0.0** (2026-10-19) — Search

## 5.13

- **v5.13.1** (2026-10-19) — Identify Groups stops showing groups already tagged
- **v5.13.0** (2026-10-19) — Each account has its own page

## 5.12

- **v5.12.6** (2026-10-19) — The Operations bars show
- **v5.12.5** (2026-10-19) — The storage bars show
- **v5.12.4** (2026-10-19) — The coverage bars show
- **v5.12.3** (2026-10-19) — "What we know about it" on the Dashboard
- **v5.12.2** (2026-10-18) — The calendar in the app's blue
- **v5.12.1** (2026-10-18) — The Dashboard's chart rows rearranged
- **v5.12.0** (2026-10-18) — Calendar view

## 5.11

- **v5.11.0** (2026-10-18) — Catalog backups with rsync

## 5.10

- **v5.10.0** (2026-10-18) — Catalog backups with BorgBackup

## 5.9

- **v5.9.3** (2026-10-18) — Tagging faces waits five quiet minutes
- **v5.9.2** (2026-10-16) — The Dashboard in thirds
- **v5.9.1** (2026-10-16) — Backups on the Dashboard; a clearer Create repository
- **v5.9.0** (2026-10-16) — Airlock runs restic itself; Backrest only on backup-host

## 5.8

- **v5.8.1** (2026-10-16) — A backup card checks it is talking about this catalog
- **v5.8.0** (2026-10-16) — Catalog backups, with Restic through Backrest

## 5.7

- **v5.7.4** (2026-10-16) — The deepface manifest carries the detector cutoff
- **v5.7.3** (2026-10-16) — The open catalog's card is 360px
- **v5.7.2** (2026-10-15) — The Catalogs page's tabs, restyled
- **v5.7.1** (2026-10-15) — The Catalogs page is about the open catalog
- **v5.7.0** (2026-10-15) — The Dashboard

## 5.6

- **v5.6.21** (2026-10-12) — A person's gallery no longer cuts its last row
- **v5.6.20** (2026-10-12) — The People page in a tenth of a second
- **v5.6.19** (2026-10-12) — A square picture on a person's page
- **v5.6.18** (2026-10-12) — A person's page takes the pet page's shape
- **v5.6.17** (2026-10-12) — Content menu order
- **v5.6.16** (2026-10-12) — Locations back under Content, and a Views group
- **v5.6.15** (2026-10-12) — A people category can be renamed
- **v5.6.14** (2026-10-12) — The face detector's cutoff, measured and settable
- **v5.6.13** (2026-10-12) — Identify people tags by category too
- **v5.6.12** (2026-10-12) — The v3 row of the version history
- **v5.6.11** (2026-10-12) — A location can be added from an event again
- **v5.6.10** (2026-10-12) — Re-rank Matches by Context can be stopped
- **v5.6.9** (2026-10-12) — Import Progress shows a running import as running
- **v5.6.8** (2026-10-11) — The airlock photos & video logo
- **v5.6.7** (2026-10-11) — The rest of the rename, and a script for homeserver's paths
- **v5.6.6** (2026-10-11) — The gateway container is airlock-gateway
- **v5.6.5** (2026-10-11) — The session cookie is airlock_session
- **v5.6.4** (2026-10-11) — airlock.lan, and shoebox.lan still answers
- **v5.6.3** (2026-10-11) — AIRLOCK_* settings, and the old names still work
- **v5.6.2** (2026-10-11) — One reader for "is login on?"
- **v5.6.1** (2026-10-11) — airlock inside: files and identifiers
- **v5.6.0** (2026-10-11) — Airlock Photos

## 5.5

- **v5.5.7** (2026-10-11) — A test that imported the app by itself
- **v5.5.6** (2026-10-11) — Identify people opens in under a second again
- **v5.5.5** (2026-10-11) — The airlock photos logo
- **v5.5.4** (2026-10-11) — A plan to rename Shoebox to Airlock Photos
- **v5.5.3** (2026-10-11) — Match Faces Within Events leaves the Workflows page
- **v5.5.2** (2026-10-11) — Re-rank by Context finishes instead of sitting at 100 %
- **v5.5.1** (2026-10-11) — Re-rank by Context no longer looks hung at the start
- **v5.5.0** (2026-10-11) — Pages that only fetch what they show, and a face pipeline in minutes

## 5.4

- **v5.4.5** (2026-10-10) — the raw EXIF blob leaves the hot table
- **v5.4.4** (2026-10-10) — the index the backend must not build itself
- **v5.4.3** (2026-10-10) — exif_data had no index on file_id

## 5.2

- **v5.2.0** (2026-10-09) — Pets

## 5.1

- **v5.1.0** (2026-10-08) — Embedding provenance, and a face model that can be changed

## 4.13

- **v4.13.0** (2026-10-07) — Locations: clustering, confirmation, and the map

## 4.12

- **v4.12.0** (2026-10-04) — Storage alerts

## 4.11

- **v4.11.0** (2026-10-03) — Live Photos as one image

## 4.10

- **v4.10.0** (2026-10-03) — Mass editing of photo dates

## 4.9

- **v4.9.0** (2026-10-02) — Accelerated services

## 4.8

- **v4.8.0** (2026-10-01) — Move-mode ingestion

## 4.7

- **v4.7.0** (2026-09-30) — Removing files, and the Removed Files report

## 4.6

- **v4.6.0** (2026-09-26) — Streaming import

## 4.5

- **v4.5.0** (2026-09-09) — Live import progress

## 4.4

- **v4.4.0** (2026-09-09) — Deployments: pack and publish an installation

## 4.3

- **v4.3.0** (2026-09-06) — Video as a first-class medium

## 4.2

- **v4.2.0** (2026-09-06) — Storage routes

## 4.1

- **v4.1.0** (2026-09-04) — Accounts: sign-in over SSL, and user management

## Before this repository

- **v3** (2017) — An AdminLTE UI; photos organised by year
- **v2** (2011) — A first UI, in HTML and PHP
- **v1** (2005) — A script: Perl, then bash and Perl, then Python
