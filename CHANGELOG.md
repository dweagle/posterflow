# Changelog

All notable changes to PosterFlow will be documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).
Versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.23.1] - 2026-12-23
### Added
- Maker Tools: a Monitor premiere can be dismissed, or held with Remind later until a week, 3 days or the day before it airs. Restore brings it back, and a quieted premiere leaves the count and the Discord summary.
- Maker Tools: poster tiles tag in one click: M on movie posters, S, 0, CLS and seasons 1 to 10 on show posters, C on collection posters.
- Maker Tools: a logo can be exported as is. An O button tag exports it in its original colors instead of white.
- Overlays: an episode card overlay that reaches a Jellyfin library has a "Move badges inside the dotted lines on Jellyfin" box. Untick it to leave the badges where you put them.

### Changed
- Maker Tools: PSD exports and Gemini edits take less of the app's memory.

### Fixed
- Overlays: overlay dates count from the Schedule Timezone, so a status badge no longer says a show airs today on the wrong day.
- Discord Notifications: "Ping on info" is saved and followed.
- Asset Upload: the Single Poster search shares its 25 results evenly between servers.
- Asset Upload: the recent list keeps its server names after the upload cache is cleared.
- Asset Search: your own artwork drives are no longer hidden by the poster Custom filter.
- Maker Tools: a browser download keeps its full name past a semicolon and keeps accented letters.
- Maker Tools: a Maker search keeps a result when filling in its other ids fails.
- Workflow: the page no longer shows a step as on when a run would skip it.
- Match Report: a media server's record no longer shows a made-up "monitored · downloaded" state.
- Asset Manager: the "Matched" tooltip no longer credits Radarr/Sonarr alone.
- Settings: the database cleanup toast shows how many records were removed.
- IDarr: asking for candidates with no TMDB key says where to add the key, and saving settings no longer reports a failure when only the cleanup after it went wrong.

## [0.23.0] - 2026-12-20
### Added
- IDarr: an optional Recheck Limit caps how many titles a run rechecks against TMDB, the longest unchecked first. Blank by default, which keeps today's behavior.

### Changed
- Jobs: every job runs in a process of its own.
  - The memory a job uses is given back when it ends, so the app stays small between runs.
  - A job still waiting when the app goes down starts when it comes back.
  - A job that has not stopped a minute after Stop is ended, and a job that dies is marked failed with the reason.
- IDarr: a file with only a TVDB or IMDb id waits in Pending Matches until it gets a TMDB id, is kept by hand or is ignored. The Pending cards and the resolve popup show the poster, the file names and links to TVDB and IMDb.
- IDarr: a run checks four titles against TMDB at once, and a run that changes nothing spends far less time in the database.
- TMDB: the app sends up to 30 requests a second instead of 20.
- Drives: Drive sync checks four folders at a time.
- Asset Upload: a job takes far less memory and reads Plex's and Jellyfin's library lists once instead of two or three times.
- Overlays: a poster or card takes far less memory while its badges are drawn.
- Overlays: an old episode badged on a video frame is checked for a real card once a week. An episode aired in the last 30 days is still checked at every run.
- Webhooks: a webhook or Single Poster run renames its own title without merging the whole library first.
- Dashboard: a thumbnail of a large image takes far less memory and time to make.
- Dependencies: rclone 1.76.1 and updated backend and frontend packages. Starlette 1.11.2, python-multipart 0.0.37 and psd-tools 1.28.0 bring security fixes.

### Fixed
- Webhooks: a new title's logo, background and square art upload with its posters. A Single Poster run does the same when artwork uploads are on.
- Webhooks: a title the server lists under a different year no longer starts a job with nothing to send.
- Asset Upload: a title's logo, background and square art upload when the server lists it under a different year.
- Asset Upload: a Radarr upgrade to another edition leaves the movie's other copies alone.
- Overlays: a title at the edge of an MDBList list no longer gains and loses its badge from run to run.
- Drives: a stuck Google Drive download is retried after a minute instead of holding the sync for five.
- Drives: the "files downloaded" count is right, and a first sync no longer lists files as already up to date.
- Community Requests: a failed TMDB search no longer sends a request with no match. The popup says why the search failed, with a Try again button.
- IDarr: a title TMDB renamed keeps its id when its IMDb or TVDB id agrees.
- IDarr: a file is no longer given the cache entry of another TMDB id.
- IDarr: an artwork drive's leftover cache entries are cleaned up, so a dropped id is no longer asked about on every run.
- Jobs: the history cleanup after a job no longer leaves the database locked.

## [0.22.3] - 2026-12-14
### Fixed
- Asset Upload: a title Plex re-matched gets its poster, season posters and artwork again on the next run. A title re-matched before this update needs one Single Poster run with Reapply on.
- Collections: a collection whose TMDB lookup got no answer keeps its poster and artwork instead of having them removed by cleanup. A run stops asking TMDB for collections after 8 failed requests in a row.

## [0.22.2] - 2026-12-14
### Fixed
- Collections: when TMDB has two collections under one name, the one that holds the collection's movies is used, so the right poster is placed. Saved collection lookups are cleared on upgrade and asked again on the next run.

## [0.22.1] - 2026-12-13
### Added
- Maker Tools: Remove Text and Make Logo can run on Nano Banana 3, Google's newest image model. Pick it in the Model list. Nano Banana 2.1 stays the default.

### Changed
- Overlays: Episode Info always writes the episode name its server has, whatever the air date. "Episode 5", "TBA" and "TBD" are no longer left off.
- Names: a show is now "show" everywhere in logs and saved data, where it was "series" or "tv_series" before. Existing installs are converted on upgrade. The upgrade is one-way, so back up first.

### Fixed
- Collections: a collection in a non-English library gets its poster. It is looked up on TMDB in the library's language, then in English, then by its TMDB id.
- Asset Upload: a Single Poster run now badges the server's own poster, season posters and episode cards, like a full run and a webhook.
- Asset Upload: a Single Poster run finds the files of a title the server shows under another name, such as a translated title or "Seven" for the folder "Se7en (1995)".
- Asset Upload: a folder with a year no longer takes the ids of a same-named title from Radarr or Sonarr unless the year matches or is one off, so a poster no longer lands on a remake.
- Asset Upload: a failed upload no longer reads "failed complete".
- Webhooks: a look-alike title, such as a sequel or a remake, no longer makes a server look ready, so its poster or badge is not skipped.
- Overlays: a dry run's summary says what it would do, and a title looked at twice in one job is counted once.
- Overlays: a run stops asking TMDB at the first rejected key and says the key was rejected.
- TMDB: every TMDB request takes its turn on the shared rate limit.
- TMDB: the TMDB key no longer shows in the text of a failed request.
- TMDB: Asset Manager and Maker Tools searches try again without the year when nothing is found.
- TMDB: a title found as the other kind, such as a show's IMDb id on a movie, is listed as the kind TMDB has it as.
- Jobs: a stopped job counts as finished everywhere, so lists refresh and Run Workflow and Detect Unmatched are released.
- Dashboard: your own custom drive is no longer counted twice.
- Maker Tools: a PSD built on a blank canvas holds each image once.
- Maker Tools: the poster check finds an untagged file whose title has a percent sign, a colon or a question mark.

## [0.22.0] - 2026-12-10
### Added
- Artwork Drives: added the LionCityGaming drive (logos, backgrounds and squareart).

### Changed
- Jobs: every job now goes by one name. The older names Plex Upload, Poster Renamer, Poster Manager and Poster Workflow are now Asset Upload, Asset Renamer, Asset Manager and Workflow everywhere, including page addresses, job logs and saved data.
  - Existing installs are converted on upgrade. The upgrade is one-way, so back up first.
  - Webhooks answer at the new asset-upload addresses. The old plex-upload addresses keep working, and old page addresses redirect.
  - Scripts: `POSTERFLOW_JOB` changes for three jobs. `poster_workflow` is now `workflow`, `unmatched` is `unmatched_assets` and `poster_renamer` is `asset_renamer`.
  - A sync run shows what it ran on, such as "Poster Drive Sync: BZ".

### Fixed
- Logs: a job's log no longer stops partway through a run after a restart, or when debug logging is switched on or off.
- Settings: Overlays can now run a script when it finishes. The Scripts section lists every job that supports one.
- Tofa: files removed from disk no longer count as a title's files, so an upgraded movie drops its old edition badge.
- GDrives: a deprecated drive's card no longer hides the drive's name and details.

## [0.21.2] - 2026-12-07
### Fixed
- Webhooks: later episodes of a season are no longer dropped when they arrive right after the first one.

## [0.21.1] - 2026-12-06
### Changed
- Overlays: the Overlays page opens faster. Save, Apply Changes, Rebuild All, and Remove All respond right away instead of after about 2 seconds. The first preview is drawn as soon as the page opens.
- Tofa: the API key hint in Settings now asks for a 'Metadata and Artwork' edits api key only.

## [0.21.0] - 2026-12-06
### Added
- Tofa: Tofa is now a media server, beside Plex and Jellyfin. Add it in Settings or the setup wizard.
  - Asset Upload sends posters, logos, backgrounds and episode cards to Tofa. The Asset Renamer and Unmatched Assets read its libraries.
  - Tofa can send the Asset Upload webhook itself when a new movie or episode arrives.
  - Overlays badge Tofa posters and episode cards, and Tools has Reset Tofa images.
  - Streaming overlay's On no service has a Tofa logo, and a new choice, The media server's logo, that follows the server each title is on.
    - A streaming overlay saved with The Plex logo now uses The media server's logo.
- Overlays: a webhook badges a title's poster and a new episode's card on the image the media server has, when there is no PosterFlow file for it. It follows the two "no Posterflow poster / card" switches.
- Overlays: Episode Info can add the episode's name in a second language: the show's original one or one you pick, under the name, over it, or in its place.
  - The name and the second name can each have their own text size.
  - Japanese, Korean and Chinese text is now drawn on badges.
  - A new Posterflow cards too switch. Off, episodes that have a PosterFlow card are left out.
- Overlays: a new Badge video frames too switch, for episodes that only have a frame from the video (Plex and Tofa). On, the frame is badged and the badge moves to a real card once the server has one.

### Changed
- Overlays: with Rounded Corners on in the Border Replacer, an overlay's edge band stays inside the border and follows its corners.
  - After updating, the next Border Replacer run and upload re-badge these posters once.
- Settings: a media server you add has its libraries switched on in the Asset Renamer and Unmatched Assets. Library Targeting is still set by hand.
- Dependencies: updated backend and frontend packages. Apprise 2.4.0 brings a security fix.

### Fixed
- Overlays: Episode Info writes a name like "Episode 5" once the episode has aired, and TBA or TBD 7 days after.
- Overlays: the Finale condition's help now says a show's last episode is a Series finale.

## [0.20.5] - 2026-12-02
### Fixed
- Overlays: Plex shows correctly get their language, HDR and audio badges when their poster is uploaded.

## [0.20.4] - 2026-12-02
### Added
- Overlays: a new Languages overlay shows a flag and a code (EN, JA) for each audio or subtitle language, on posters and episode cards.
  - Three styles: Round, Square and Half, with Kometa's flags and the Inter Bold font bundled.
  - Choose which languages show, their order, flag and code. Six start switched on.
  - A second Languages overlay can cover the same library, so audio and subtitle flags can sit on one poster.

### Fixed
- Asset Upload: a show's poster no longer lands on the movie that shares its TMDB number, or the other way round. (Thanks, raphhgg!)

## [0.20.3] - 2026-11-30
### Fixed
- Overlays: Workflow and Asset Upload correctly badge items and episodes that have no PosterFlow file, when those switches are on in the Overlays page settings.
- Overlays: a Custom badge color typed with an opacity (#RRGGBBAA) no longer resets on save.
- Overlays: color boxes add a missing # and can pick black for an empty color.
- Asset Cleanup: collection poster folders are kept when a media server does not answer.

## [0.20.2] - 2026-11-30
### Changed
- Overlays: Custom card overlays have episode conditions: its own label or tag, Finale, Season number and Episode number.
- Overlays: a Custom card overlay's conditions now fit episodes. Ones marked (show) read the show.
- Overlays: a Custom text badge can have its own text color.
- Overlays: the text outline option is back for Custom and Credits Scenes.

## [0.20.1] - 2026-11-29
### Changed
- Overlays: a run badges four items at once, and Remove All puts posters and cards back four at a time.

### Fixed
- Notifications: cleaned up some misleading warning and upload notifications.
- Overlays: the Overlays page lays out cleanly on phones and small windows.

## [0.20.0] - 2026-11-29
### Added
- Episode Cards: a new artwork type, the title card of each episode. It is off until you switch it on.
  - Artwork drives sync cards from a `cards` folder once Episode Cards is picked in the drive's settings.
  - Asset Renamer places them (new Episode Cards choice under Include) and Asset Upload sends them to Plex and Jellyfin, with separate switches for full runs and webhooks.
  - Artwork Finder: a new Episode cards section adds a season's cards from TMDB or TheTVDB.
  - Unmatched and the Dashboard count episodes missing a card. Drive Usage, Asset Search and IDarr handle cards too.
- Overlays: card overlays put Rating, Resolution, Audio and Custom badges on episode cards.
  - A new Episode Info overlay writes the episode number, air date and name on each card.
  - Episodes without a PosterFlow card are left alone, unless you switch on badging the card your media server already has.
  - Jellyfin's episode list cuts off the sides of a card. The preview shows where, and badges are kept inside it on Jellyfin.
- Tools: the image resets and Clean up Plex uploads cover episode cards, and the Plex reset has a Check every item switch.

### Changed
- Jobs: progress is no longer saved to the database on every item, which speeds up large runs.
  - A single drive sync of 16,000 files spends under a second on its database step, down from about 30.
  - Reset images, Plex cleanup and Overlays runs with little to do no longer spend about a minute updating their status.

## [0.19.8] - 2026-11-26
### Added
- Community Requests: makers can un-reject a request or list item, and rejecting now asks for a reason.
  - An unrejected request is open for claims again and its Discord thread reopens.
  - The requester sees the reason on the request and in its Discord thread. Makers see it on a rejected list item.
- GDrives: drive cards show a cloud-off icon when Sync from Google Drive is off.
- Artwork Drives: added the Solen drive (logos, backgrounds and squareart).

## [0.19.7] - 2026-11-24
### Added
- Overlays: link an overlay to holidays or border rules with the new Border Link row on the Overlays page.
  - Posters that got that border use the linked overlay in place of the normal one.
  - A linked overlay is previewed on its holiday or rule border on the Overlays page.
  - Run the Border Replacer or a Workflow with Border Replacer, etc. once after updating so your posters are matched to their holiday or rule.

### Fixed
- Webhooks: a webhook for a new title no longer strips the borders from your other posters when Auto-Run Border Replacer is off.
- UI: popup buttons stay on screen in mobile browsers.
- Logs: the Logs page is easier to read on phones and small windows.

## [0.19.6] - 2026-11-22
### Fixed
- Maker Tools: PSD exports keep Photoshop 2024+ smart objects intact.

## [0.19.5] - 2026-11-22
### Added
- Overlays: export overlays to a file and import them on another PosterFlow, images included.
  - Pick one, some or all overlays to export or import.
  - Imported overlays are added switched off.
  - Library picks, on and off switches, and server or Arr instance names stay out of the file.

### Changed
- Overlays: a Custom overlay can hold up to 300 badges, up from 30.
- Overlays: overlay settings no longer load with the general settings.

### Fixed
- Overlays: custom badges correctly match a show's network. Network is now its own condition, separate from Studio on servers that separate them.
- Plex: a label or genre named with just a number no longer matches the wrong titles, in custom badge conditions and border rules.

## [0.19.4] - 2026-11-22
### Added
- Overlays: a Custom overlay puts your own badges on movie, show and season posters, as an uploaded image or as text.
  - One overlay holds several badges, each with its own image or wording, size, weight and conditions.
  - Conditions: labels, genres, collections, studios, Radarr and Sonarr tags, file details, TMDB facts and charts, and MDBList, TMDB or your own id lists.
  - Values to pick from fill in from your media servers, Radarr, Sonarr and TMDB.
  - Text badges can show the poster's own runtime, rating, release date and more.
  - Overlays that share a group show only the one with the highest weight.

### Fixed
- Overlays: Resolution and Audio badges stay on when Plex or Jellyfin fails to give its file details. Those posters are left as they are until the next run.
- Overlays: overlay tabs wrap onto a new line instead of running off the page.

## [0.19.3] - 2026-11-19
### Added
- Overlays: a Credits Scenes overlay badges movies that have a scene during or after the credits, using TMDB.
  - Separate badges for post credits (PCS), mid credits (MCS) and both (M+P), each with its own switch.
  - Styles: the yellow Stinger icon, or lettered badges in yellow or transparent, with or without a border.
  - Text style: type your own wording and pick a text color for each scene.
  - Any bundled badge can be replaced with your own image.

### Changed
- Dependencies: updated backend and frontend packages.

### Fixed
- Asset Upload: a slow or unreachable Plex or Jellyfin no longer fails the whole job. The other servers still get their posters.
  - The silent server is tried again three times, 30 seconds apart, in webhooks, full runs and single uploads.
  - The job's final message and the notification name the server that did not answer.
- Tools: number boxes can be cleared and retyped without snapping to 0.

## [0.19.2] - 2026-11-15
### Added
- Photopea/Photoshop Plugins: Thank you Bostafari for your work on this! Upload and Complete buttons. A finish can upload its posters and complete the request by itself, and plugin uploads go wherever the app's Upload button is set to send them. (Photoshop plugin 1.3.4 - reinstall the .ccx to pick it up.)
  - Photoshop: Edit in tab opens a poster or logo in its own tab, Send back returns it, and Save BG saves the edit tab as the title's background. Edit in tab and Send back can be given F-keys.
  - Right-click LIMITED SERIES to finish a limited series. Right-click SHOW with one poster asks which seasons to make.
  - Warns about a blank canvas before exporting. Errors show in red and stay until dismissed.

### Changed
- Asset Upload: all settings are on the first tab, and Manual Uploads holds the run buttons and their options.

### Fixed
- Security: app password no longer breaks PSD exports, downloads and images
- Asset Upload: a media server that is removed and added back keeps its Library Targeting, so its posters keep uploading.
- Asset Upload: Single Poster Upload sends artwork when Upload artwork is on.
- Webhooks: a Sonarr webhook handles a show in one pass when its poster/overlay needs a refresh, improved logging for shows.
- Webhooks: the Discord notice for a missing poster gives the real reason
- Plugins: the blue bolt no longer exports every season when left blank, and a finish stops if you switch to another document.
- Overlays: opening the Overlays page no longer fills the logs with border rule lines.
- Match Report: no longer says to rename a folder that belongs to a different movie or show with the same title.

## [0.19.1] - 2026-11-13
### Added
- Overlays: Audio has a "Same line as Resolution" switch. With both overlays on the Lettering style, the audio is drawn at the end of the Resolution badge after a dot, as one line (4K · DOLBY VISION · DTS:X).

### Changed
- Overlays: the bundled Avenir font is replaced with Albert Sans, and the licenses for bundled badge art and fonts are now stated. Lettering badges may look slightly different.  Users who had this font set will get the new font automatically put in place.

### Fixed
- Webhooks: a webhook job now checks with the media servers API every 5 seconds, for up to 90 seconds, until the media server has the title ready, instead of searching once and retrying on a fixed delay.
  - Plex: a new item is left alone until Plex has finished loading it.
  - Jellyfin: artwork is sent again with the poster when Jellyfin brings an item back with its own images.
  - Editions: no false edition change in a job that covers only some libraries, and a Radarr upgrade clears the upload record only when the edition really changed.
- Overlays: special characters a badge font lacks are now drawn instead of missing.
- Overlays: Lettering-style Resolution badges now match Audio badges in height.

## [0.19.0] - 2026-11-11
### Added
- Overlays: badges on posters for status, rating, content rating, resolution, audio, edition and streaming service.
  - While overlays are on, they are part of every upload. The Workflow upload step, webhooks, manual uploads and scheduled Asset Upload runs all send the poster with its badge already drawn on.
  - A badge is redrawn when it goes stale, and a scheduled Overlays job keeps badges current between uploads.
  - The new Overlays page has a live preview, per-library picks and custom badge image uploads.
  - Kometa users: do not run PosterFlow overlays alongside Kometa overlays. Each will keep replacing the other's poster.
  - Kometa users: turn off `assets_for_all` too, or Kometa puts the plain poster back once its item cache expires. Keep the assets folder itself, as Kometa still needs it for collection posters.
- Tools: a new Tools page for maintenance jobs, with a tab each for media servers, the Arr Renamer and the Arr Upgrader. Tools can be scheduled and show in the sidebar, Dashboard and Logs. Settings are saved as named profiles for each Sonarr and Radarr instance.
- Tools (Media Servers): Plex can remove old uploaded images or put images back to the server's own. Jellyfin can clean its image cache or put images back to the server's own.
  - The Plex image cleanup deletes files from Plex's Metadata folder directly. PosterFlow needs that folder mounted with write permission, and its path set under Plex Metadata folders on the Tools page.
- Tools (Arr Renamer): renames files and folders in Sonarr and Radarr a few items at a time. It tags what it has checked so the next run carries on from there, holds back renames that look wrong, and confirms every file is still there afterwards.
- Tools (Arr Upgrader): has Sonarr and Radarr search for better releases a few items at a time. It can search everything, only what is below its quality cutoff, or only what is missing, with filters by tag, quality profile, age and title. Reports what was grabbed and whether each grab imported, failed or got stuck.
- Thank you Riyu and BZ for the legwork on the Arr Renamer and Arr Upgrader. Their scripts were the reference for both.
- Border Replacer: holidays and Plex rules can set their own border width.
- Notifications: Tools (Media, Arr Upgrader, Arr Renamer) get their own on/off switch.

### Changed
- Asset Upload: (performance) full runs handle four assets at a time with one upload per title, and Plex collections and border rule lookups are read in batches.
- Asset Upload: when a run covers both Plex and Jellyfin, the upload notification lists what each server received.
- Renamer: items with no TMDB/TVDB/IMDb id are named in the warning.
- Backup: backups now include custom badge images for overlays.
- UI: a shared design system gives pages a more consistent look.
- Docs: the wiki is updated with a page for each new app feature and new screenshots.
- Dependencies: rclone 1.76.0 and updated backend and frontend packages.

## [0.18.6] - 2026-11-02
### Fixed
- Asset Upload: an edition upgrade no longer strands posters and artwork. The webhook waits for the edition-aware server to scan the new item in, even when another server already took the poster, and clearing a webhook target's upload records now covers the title's artwork as well as its posters.

## [0.18.5] - 2026-10-30
### Added
- Scheduling: schedule cards now show which workflow they run.

### Fixed
- Webhooks: an upgraded movie now waits for Jellyfin to finish its rescan before the poster goes up, retries target only the servers still waiting, and webhook logging is cleaner.

## [0.18.4] - 2026-10-28
### Fixed
- Asset Upload: posters the media server no longer shows are re-sent instead of being skipped as already uploaded. An arr upgrade re-import can clear an item's poster on Jellyfin, and the upload cache used to trust its own record and leave the item blank until a Reapply. Each upload now records what it put on the server and checks that before trusting the cache, in full runs and webhooks alike.
- Asset Upload: a poster with no recorded upload is now verified against the server instead of being adopted as current, so items uploaded before this release get checked rather than assumed.

### Changed
- Dependencies: rclone 1.75.2.

## [0.18.3] - 2026-10-27
### Fixed
- Webhooks: when one media server has scanned in a new item but another hasn't, retries now target only the servers still waiting.

## [0.18.2] - 2026-10-25
### Added
- Settings: hide a poster style across the app — new Hide CL2K / Hide MM2K switches in General remove the style you don't collect from views. One style always stays visible.
- Community Requests: the "No MM2K" button is now a Hide menu with MM2K, Anime, and Non-English filters, on both the Requests and Lists boards.

### Fixed
- Drives: stale sync counters clear once a drive's folder and index are gone.

## [0.18.1] - 2026-10-23
### Added
- Photopea/Photoshop Plugins: right-click COLLECTION finish via the c-filtered tag batch, with SPECIALS / COLLECTION / LIMITED SERIES chips in two rows. Finishes now fail clearly on a missing LOGO group (except MM2K), the top-level LOGO lookup unfreezes Photoshop finishes, Square Art restores the square after a click-deselect, and the crop buttons are color-coded (red cancel, green Crop). (Plugins 1.3.3 — reinstall the Photoshop .ccx to pick it up. Thank you Bostafari for the legwork on these!)

### Changed
- Dependencies: Pillow 13.0.0 and updated frontend packages, clearing all current security advisories.

### Fixed
- Jobs: a job whose runner fails without closing its record is now finalized, so stopped scheduled syncs no longer leave a stuck "Stopping…" row.
- Scanner: a flat drive stays flat when a stray folder sits beside its posters, instead of the folder collapsing the whole drive's layout detection.

## [0.18.0] - 2026-10-19
### Added
- Maker Tools: maker cards now offer Remove Text and Make Logo buttons on image previews powered by Gemini. Render a text-free redraw of artwork or a transparent logo PNG, and Keep a result to turn it into a gallery tile ready for PSD export. Requires a Gemini API key in Settings.
- Community Requests: moderator tools: match id-less requests, upgrade a season request to a show request, and remove any request.
- Community Requests: original-language requests now show the language on the request card, and the original-language badge lights up.

### Changed
- Scanning: poster and artwork folders are listed without a per-file stat, fixing long "Sync All" stalls on network shares.
- Drives: removed the Reitenth MM2K drive from the community list.

### Fixed
- Maker Tools: the gallery stays still when switching seasons or tabs, and at the bottom of the page.
- Community Requests: person requests no longer match the show or movie that shares their TMDB id.
- Match Report: collection rows no longer blame same-named movie folders.
- Unmatched Assets: the Ignore Unmonitored help text stays inside the Detection Settings card.

## [0.17.4] - 2026-10-16
### Added
- License: the project now ships an MIT License file, noted in the README.

### Fixed
- Webhooks: new season posters now upload correctly for shows whose Sonarr title differs from the Plex title (like "(US)" or year suffixes).

## [0.17.3] - 2026-10-12
### Changed
- Asset Upload: full runs now scope each placed folder to its Arr instance's libraries.  No upload behavior changes, but this cleans up logging.
- Asset Upload: the Plex index is built from lightweight listing rows instead of full plexapi objects, roughly halving the memory peak (730 → 335 MiB on a large library) and speeding up indexing.

## [0.17.2] - 2026-10-11
### Added
- Unmatched Assets: a "Needs attention" badge and dashboard note for placed folders detection can't use.
- Media Servers: the agent's original title is carried as an alternate title for better matching.

### Changed
- Performance: job output stays out of the settings fetch and per-item stats lazy-load, making Settings and page loads much lighter.
- Logging: warns when a source rejects its API key, and says when a library's items carry no ids so run summaries stop misleading.

### Fixed
- Plex: ids are now read from legacy agent GUIDs (HAMA, TheTVDB, TheMovieDB, IMDb), so legacy-agent libraries match and upload correctly instead of being silently skipped.
- Asset Upload: posters apply to id-less server items that share the placed folder's name.
- Jellyfin: virtual (future) seasons no longer count as missing posters when "display missing episodes" is on.
- Match Report: replays the unmatched lookup on the placed folder.
- Stats: the thumbnail cache is swept so it stops growing.

## [0.17.1] - 2026-10-10
### Changed
- Match Report: reports now build as a background job instead of making the modal wait, and they inspect the item's placed folder with verdicts on what's actually there. Artwork wording cleaned up.

### Fixed
- Settings: saved API keys can be removed again from the Settings page.

## [0.17.0] - 2026-10-09
### Added
- Notifications: Apprise support alongside the native Discord notifications. Add Apprise URLs in Settings to send job notifications to any of the services Apprise supports.

### Fixed
- IDarr: artwork and PSD drives no longer appear in the poster drive pickers.

## [0.16.8] - 2026-10-06
### Added
- Settings: a schedule timezone setting — schedules can run in a timezone of your choice, with timestamps stored UTC-aware under the hood. (Thanks, mvanbaak!)

### Changed
- Rclone: better Google Drive token validation and error handling.

### Fixed
- Asset Upload: stale collection posters no longer land on same-titled movies.
- Asset Cleanup: a type's folders are kept when its arr instance is unreachable, instead of being treated as orphaned.
- Backup: restores now go through SQLite's backup API, and snapshot errors fail closed instead of producing a bad backup. (Thanks, mvanbaak!) 
- Sync: recovers from database errors, and finished jobs stay at 100% instead of showing stale progress.(Thanks, mvanbaak!)
- Database: the Alembic URL escapes % characters, and every model is registered with Alembic. (Thanks, mvanbaak!)

## [0.16.7] - 2026-10-02
### Added
- Community Requests: the Maker Tools Upload button now opens an in-app picker over the server's export folders, pre-selecting the newest export for each requested slot. No more fighting the OS file dialog over network shares. (Requires an export folder to be set in PSD export settings.)
- Maker Tools: two new PSD settings. Turn the Requests Upload export picker off, and choose whether an upload posts to Discord, adds to IDarr, or both.
- Maker Tools: a Monitor filter for poster status.

### Changed
- Photoshop Plugin: exports save JPGs at quality 9 and scrub Photoshop metadata. (Photoshop plugin 1.3.1 - reinstall the .ccx to pick it up.)

### Fixed
- Dashboard: job message text aligns left.

## [0.16.6] - 2026-09-30
### Changed
- Settings: the rclone/Google Drive credentials guide is rewritten with click-to-open screenshots. Service-account setup leads as the simpler route, with the OAuth steps (including Google's new Branding requirements) covered for makers who upload to their own drives.

## [0.16.5] - 2026-09-29
### Fixed
- Scheduler: the local timezone is now resolved by name, so scheduled jobs run at the right local time (#11). If the host has no zone name, the scheduler warns and falls back to UTC.

## [0.16.4] - 2026-09-28
### Added
- Border Replacer: rounded corners - set a per-style corner radius to match players that clip poster corners. The border band and the template's inner glow continue around the arc. Solid and gradient borders only.
- Docker: a UMASK environment variable so container-created files can be group-writable.

### Fixed
- Native install: numpy version constraints adjusted for FreeBSD compatibility, with build notes added to the install guide.

## [0.16.3] - 2026-09-26
### Added
- Community Requests: new "all collection movies" and "original-language" request flags, and a collection's movies now fold into its request card so makers can see what it covers.
- Community Requests: searches fall back to TheTVDB for shows TMDB can't match.
- GDrives: new community drives that join the preset list are flagged with a sidebar "New" badge and card tags - cleared when you open the page, subscribe, or dismiss.
- Maker Plugins: right-click a MOVIE/SHOW chip to run its finish pipeline in Photoshop and both Photopea panels. The Square Art tool now keeps selections pinned at the poster edges. (Photoshop plugin 1.3.0 - reinstall the .ccx to pick it up.)

### Changed
- Community Requests: the request modal got compact fields, a single style row, and it stays put while you edit.
- Photoshop Plugin: much snappier buttons and chips.

### Fixed
- Photopea Plugin: the panel's document watcher no longer kicks you out of text boxes while typing.
- Community Requests: the custom-request box hides once a TMDB match is selected.

## [0.16.2] - 2026-09-22
### Fixed
- Dashboard: artwork thumbnails now load when an app password is set. The artwork image route is exempt from the password like the poster routes already were.

## [0.16.1] - 2026-09-22

### Fixed
- Sidebar: improved IDarr item spacing and badge alignment.
- Maker Tools: the gallery's tabs have hover tips on all tabs.
- Maker Tools: the gallery's Seasons tab now dims when a source has no season images — or doesn't carry the show at all.
- Maker Tools: Apple TV picks the right show among same-named titles by premiere year.
- Maker Tools: poster fitting keeps top alignment without cropping.

## [0.16.0] - 2026-09-18
### Added
- Asset Search: the Poster Search page is now Asset Search, with an artwork mode.
- Any drive file can be pinned as a poster/artwork override via "Use for…" in Asset Search or Drive Usage. Pinned overrides stick until you remove them.
- Maker Tools: maker and artwork cards now have IDarr drop targets, with a sticky scope picker on every Maker Tools view. Drop an image on a card to quick-add it to the selected scope.
- Sidebar (IDarr): an IDarr scope picker sits right on the sidebar for a quick view of the selected scope. The Community Requests page gets a sticky scope picker that slides while scrolling.

### Changed
- Dependencies: Python 3.14 base image, rclone 1.75.1 (rclone security advisories), and latest backend/frontend packages.

### Fixed
- Maker Monitor: items whose premiere dates changed after a run now update correctly or fall off the list.

## [0.15.6] - 2026-09-14
### Fixed
- Photoshop Plugin: Alt-click tagging no longer sticks (Photoshop plugin 1.2.1 - reinstall the .ccx to pick it up.)

## [0.15.5] - 2026-09-13
### Added
- Photopea/Photoshop Plugins: Alt-click a layer to rename/tag it with season/show/movie, plus new MOVIE/SHOW chips — in both panels. (Photoshop plugin 1.2.0 - reinstall the .ccx to pick it up.) Thank you Bostafari for the legwork on this!
- Maker Tools: TMDB collection cards now borrow the logo from the collection's first movie when the collection itself has none.

## [0.15.4] - 2026-09-11
### Fixed
- Maker Tools: request/list titles with only a TheTVDB id — or a dead TMDB id correctly get an image gallery instead of an empty card.
- Maker Tools: the "Search Drives" check covers shows that only have a TheTVDB id.

## [0.15.3] - 2026-09-10
### Added
- Maker Tools: poster reminders — a clickable bell on maker cards plus a Reminders tab on the Maker Tools page.
- Maker Tools: Apple TV Artwork joins TMDB, TheTVDB, and fanart.tv as an artwork source in the maker card and the Artwork Finder.
- Dashboard: the recently synced carousel follows the coverage scope — clicking Posters / Logos / Backgrounds / Square Art in the coverage card swaps the carousel to that type.

### Changed
- Maker Monitor: new-season checks now ask TVDB first and fall back to TMDB when no TVDB key is set. Ended/canceled shows are cached for 30 days with periodic rechecks for revivals, making Monitor run faster.

### Fixed
- IDarr: ignore entries are now keyed by title so they survive stripped tags and conflict cards.
- Maker Tools: the gallery keeps its shape while loading and switching sources.
- Border Replacer: holiday date ranges now include the full last day.

## [0.15.2] - 2026-09-04
### Added
- fanart.tv added as an image source. Add your fanart.tv API key in Settings → General → API Keys and both the Maker Tools gallery and the Artwork Finder get a fanart.tv tab.
- IDarr: a pending quick-add drop can now be ignored or uploaded straight from the popup.Handy for custom collections and other items that naturally don't match.
- Maker Tools: the Seasons tab now auto-loads the first season's posters.

### Changed
- Drive Usage: "remove all overrides" now confirms with the in app dialog instead of a browser popup.

### Fixed
- Update refresh banner: only prompts when the server version is actually newer than the loaded bundle.
- Drive Usage: the Overrides count refreshes as soon as a drive modal pins or unpins an item.
- Maker Monitor: "needed" item cards correctly show their description.
- Match Report: improved verdict and ID warnings.

## [0.15.1] - 2026-09-01
### Fixed
- Settings: media server and arr instance removals correctly save upon deletion.
- Settings: media server card sizing fixed, and new instances get type-aware default names (Plex vs. Jellyfin).
- Maker Tools: Apple Art searches now include the China (CN) storefront in the filter for U.S search.

## [0.15.0] - 2026-08-30
### Added
- Jellyfin: full support alongside Plex — add Jellyfin instances in Settings, and library browsing, matching, and poster/artwork uploads all work through a new provider media server layer.
- Arr-less mode: Sonarr/Radarr are now optional - libraries can be sourced directly from Plex or Jellyfin, and renaming, unmatched detection, cleanup, match reports, and uploads can all work without the arrs.  Using arrs is still recommended.
- Webhooks: new Plex and Jellyfin webhook receivers, so uploads can be triggered by media-server events as well as Sonarr/Radarr imports.

### Changed
- Plex Upload is now Asset Upload — pages, settings, and logs renamed to reflect uploads to any media server.
- Setup Wizard & Settings: media-server instance management covers both Plex and Jellyfin, with arr-less configuration available.

### Fixed
- Dashboard: the recently synced posters preview now uses resized thumbnails instead of full-size images.

## [0.14.3] - 2026-08-26
### Added
- Asset Manager: the drive usage reports is now a tab on the Drive Priority page, with per-item overrides and cross-drive comparison. Populates after a Rename run.  Users can now choose individual posters/artwork to override drive priority.
- Artwork Drives: added the WenIsInMood logo-only drives (#1 English, #2 original language).

### Fixed
- Plex Webhoook: locked-database errors now fail the job instead of freezing it.
- Matching: artwork TMDB-id matches are better guarded against movie/TV namespace collisions.
- Community Requests: Discord notifications re-fire for recent requests that never got a thread.

## [0.14.2] - 2026-08-20
### Added
- Drive Priority: last rename drive usage reports for poster and artwork drives. A collapsible per-drive bars showing items used vs. matched but outranked by higher-priority drives. A view modal (Used / Not used) and txt downloads. Data populates on the next rename run.

### Fixed
- Maker Tools: improved PSD export handling.

## [0.14.1] - 2026-08-16
### Added
- Unmatched Assets: modal items can now be sorted by date added or release date (from Sonarr/Radarr, or Plex for collections). Dates populate on the next Unmatched run.
- Maker Tools: an air-date indicator on the seasons badge flags unaired seasons at a glance.
- Plugins: the Square Art button now starts with a default 1000×1000 selection. (Photoshop plugin 1.1.1 — reinstall the .ccx to pick it up.)

### Fixed
- Maker Tools: PSDs with Photoshop 2024+ linked layers (v8) no longer produce exports Photoshop refuses to open — files are saved Photoshop-compatible.
- Maker Tools: Apple TV art lookups for Japanese shows default to the US store. 
- Dashboard: layout fixes for the active jobs bar and queue popover.

## [0.14.0] - 2026-08-14
### Added
- Native install: PosterFlow can now run directly from a source checkout without Docker. Verified on Linux (systemd service) and FreeBSD. Install guide at docs/native-install.md and linked on main readme.md.
- GDrives: the poster drives page now has links to the community drive recommendations page.

### Changed
- WebSocket: routine cleanup-race warnings no longer appear in logs when connections close.

## [0.13.10] - 2026-08-12
### Changed
- Drives: bulk poster and artwork subscribe/unsubscribe now adds and removes drives from Drive Priority automatically
- Poster Renamer: destination directory creation now has error handling for tmp staging.
- Match Report: verdicts report yearless folders
- WebSocket: a disconnect watcher detects dropped connections and cleans them up.

## [0.13.9] - 2026-08-11
### Added
- Photopea/Photoshop Plugins: a Square Art crop tool in both plugins — opens the poster art in its own tab, crops a preset or marquee square (upscaling smaller art), and saves to the squareart folder (in-app) or downloads (standalone) before returning to the PSD.
- Photopea/Photoshop Plugins: a Poster button pulls the selected poster layers out of a PSD as JPGs named by tag (Season N / Specials / plain title), saved to a new poster export folder configured under "PSD Poster Pulls" in Maker Tools.
- Plugins: the batch gradient safety net is now optional — a "Force gradient visible" checkbox in the batch bar (on by default, remembered across sessions).

### Changed
- Plugins: Fit Poster and New Export now cover-fit posters down to the template's bottom guide.
- Photoshop Plugin: the panel now matches the Photopea layout, with theme-aware colors and a fixed message strip reporting saved/downloaded exports.

## [0.13.8] - 2026-08-08
### Added
- Security: a new `ALLOWED_FRAME_ORIGINS` environment variable lets you list origins (e.g. an Organizr dashboard) allowed to embed the app in an iframe. Leaving it empty keeps the strict same-origin default.

## [0.13.7] - 2026-08-08
### Fixed
- Photopea Plugin: update X-Frame-Options handling for Photopea plugin iframe

## [0.13.6] - 2026-08-08
### Added
- Artwork Finder: two new options for artwork. "From folder" copies a background and square art from a server-side folder into the scope under IDarr's canonical name, and "Text logo" builds a collection-style logo with live preview, font pickers, and tracking/width controls.
- Docs: a community drive recommendation page on GitHub Pages- tabbed guides with sortable tables, copy buttons on drive IDs, and sample poster previews. <https://dweagle.github.io/posterflow/gdrives/>  Thank you Chris.DC!

### Changed
- Plex Upload: improved end summary loggging and discord messaging.
- Logging: more detailed asset-merge logging.
- Dependencies: rclone 1.75.0 and latest frontend/backend packages.

### Fixed
- Plex Upload: artwork matching settles movie-vs-show title ties via the *arr index, so logos/backgrounds are no longer silently skipped.
- Photopea/Photoshop Plugin: the Logo button's export filename now gets the " - logo" suffix. (Thanks, Bostafari!)
- Settings: Google Drive storage path handling is now environment-aware.

## [0.13.5] - 2026-08-06
### Added
- Unmatched Assets: a per-item match report — a diagnosis button on unmatched items opens a popup explaining why the item didn't match, with a downloadable report file you can share for support.

### Fixed
- Artwork Finder: the square-crop overwrite confirmation now pops up over the modal correctly.
- Setup Wizard: library keys are now compared consistently, so unchanged Plex library configs are no longer flagged as changed.

## [0.13.4] - 2026-08-04
### Added
- Backup: scheduled backups with configurable location and retention, run via a new "backup" job type in the Scheduling tab.
- Unmatched Assets: a per-item ignore list — hide items from detection with the eye-off button on modal rows or a manual form under Detection Settings. The legacy "Ignore collections" list migrates over automatically.
- Update banner: open tabs now detect a server update and prompt to refresh, so long-lived tabs stop running stale code. Dismissing snoozes it for 24 hours. (First appears on updates after 0.13.4.)

### Changed
- Unmatched Assets/Modal: removed the Google search button and slimmed row actions.
- Plex API: the app now identifies itself to Plex with a stable client identity and updated headers.
- Community: unmatched views show per-style made/claimed checks (blue = CL2K, green = MM2K, gray = legacy, amber = claimed); a tooltip notes a made poster may not be uploaded yet.

### Fixed
- IDarr: ID-keyed files are now honored and collection ignores are badged correctly.

## [0.13.3] - 2026-08-02
### Changed
- Community Requests: submissions now require membership in the Discord server, and submission content is verified server-side.
- Community Requests: a short-lived read cache for requests and the claim index reduces repeat calls to the Supabase server.

## [0.13.2] - 2026-08-01
### Added
- Artwork Finder: the My Drive tab can now compare against poster source drives- the artwork drive, plus one per IDarr poster scope. Picking a poster scope lists everything in that library and measures artwork gaps against it, including items with no artwork pulled yet.

### Changed
- Artwork Finder: browsing a title now lists shows language tagged items but filters textless first. Batch Pull still auto-picks only textless backdrops at its configured minimum width.

### Fixed
- Job Logs: search no longer lags on very large logs
- Artwork Finder: collections now report items correctly
- Artwork Finder: series artwork carrying only a `{tmdb-…}` tag no longer gets confused with the movie sharing that id number

## [0.13.1] - 2026-07-31
### Added
- Artwork Drives: added the BZ artwork drive.

### Changed
- Photoshop Plugin: clearer server link status messaging.  (Plugin will have to be reinstalled using the .ccx package. Settings will be saved.)

## [0.13.0] - 2026-07-31
### Added
- Poster Drives: added the Chodeus CL2K drive.
- Drives: unsubscribing now asks before removing, with an opt-in to delete the drive's downloaded files. Asset Cleanup prunes posters from unsubscribed drives so they stop skewing style counts.
- Artwork Drives: each drive can now sync only the artwork types you want. Pick types when subscribing or in the drive's settings; turning a type off deletes its already-synced files (with a confirmation).
- Photoshop: ported the Photopea plugin to native Photoshop — season/single/sequel/year chips, save/JPG/logo exports, tag batches with collection logos, and a PosterFlow server link that auto-opens queued exports. Downloadable as an installable .ccx from the PSD settings modal.
- Photopea Plugin: expanded tag language from Berzerker's batch script (ranges, aliases, cls, Collection suffix, dedupe, filterable runs) plus collection logo placement.
- Photopea/Photoshop Plugin: logo-group PNG export and Season-YYYY year chips in both panels.
- Maker Tools: a new editor toggle lets each export target Photopea or the Photoshop plugin.
- Maker Tools: gallery logos and backdrops get a save-to-folder button, and posters get the square-art crop tool — each saves to its configured export folder using the artwork-drive filename, with an overwrite confirmation.
- Asset Renamer: the Include selection now warns Kometa users to keep `dimensional_asset_rename: false` — with it on, Kometa renames placed logos to backgrounds in the assets folder.
- Border Replacer: solid border colors now carry over when switching to gradient borders, including holiday preset defaults.

### Changed
- Maker Tools: the tag picker now covers the full plugin tag language, and the PSD settings modal is reorganized into a compact two-column layout with a Photoshop plugin download link.
- Community Lists: the claimed items filter now includes open items for makers.

### Fixed
- Renamer: style attribution now resolves by drive folder, so whole drives no longer vanish from the style report as "Unknown".
- Renamer: the tmp/ staging prune now removes stray artwork files, and tmp→destination copies skip artwork — artwork is placed straight to its real destination, so tmp residue no longer spreads.
- Unmatched Assets: an empty or unreadable destination folder no longer reports "100% complete" — every eligible item is counted as missing, and the log says why.
- Asset Cleanup: stale posters left when a drive changes image format (a `poster.png` beside the live `poster.jpg`) are now pruned, matching artwork handling.
- Asset Cleanup: posters from unsubscribed drives are removed from `tmp/` as well as the destination, so they stop being copied back and re-deleted on every run.
- Job Logs: log search no longer freezes during searching of large logs.
- Missing Posters / Poster Style modals: the per-item buttons (TMDB, Maker, Google, TPDB, Request) now wrap onto another line on narrow screens instead of overflowing.

## [0.12.3] - 2026-07-27
### Added
- Artwork Drives: added the Bostafari drive.

## [0.12.2] - 2026-07-26
### Added
- Artwork Drives: added the MiniMyself and TokenMinal drives.

### Changed
- Drive Sync: NAS/OS junk (Synology `@eaDir` thumbnails, `#recycle`, QNAP `@Recycle`/`.@__thumb`, `.DS_Store`, `Thumbs.db`, and similar) is now filtered out of drive downloads and personal-drive uploads automatically.

### Fixed
- Community Requests: simultaneous show/season requests merge correctly and notify

## [0.12.1] - 2026-07-26
### Added
- Artwork Drives: added the tarantula212 drive.

### Changed
- Maker Tools: TVDB season mapping now handles year-numbered shows (seasons labeled by year instead of sequential numbers).

### Fixed
- Maker Tools: the Specials badge now only shows when TVDB specials actually have an episode count.
- Community Requests: corrected the TMDB link on person collection posters.
- Logs: fixed log page freezing and stuttering in Safari.

## [0.12.0] - 2026-07-25
### Added
- Artwork: logos, backgrounds, and squareart are now available assets alongside posters. Artwork drives can be added, synced, and scheduled just like poster drives, and posters + artwork flow through one shared engine for drive sync, matching/renaming, unmatched detection, cleanup, Plex upload, and database maintenance (orphaned artwork records are detected and cleaned like posters). Discord notifications include artwork reporting.
- GDrives: subscribing to a poster or artwork drive now offers to add it to the Drive Priority list, with a "don't ask again" preference. Unsubscribing removes the drive from the priority list, and re-subscribing restores it to its previous position. (Bulk subscribing still requires manual addition to priority list.)
- Logs: live WebSocket log streaming replaces file polling, with an improved Logs page and search feature.
- IDarr: configurable duplicates retention window — aged duplicates are auto-deleted after N days (0 keeps them forever).
- IDarr: per-phase sync progress reporting, and targeted runs (resolve-and-rename, conflict Keep, quick-add) now queue behind an active job instead of being refused.
- IDarr: single-item drops (sidebar drop, community cards, IDarr page) now upload only the touched files as their own job with separate log and progress, batched into one rclone call, instead of triggering a full scope sync.
- Maker Tools: Google and ThePosterDB search links, with the maker card's link row replaced by service icon links (TMDB, IMDb, TVDB, Apple TV, Google, TPDB). Google searches carry the year and ThePosterDB searches are scoped by media type.
- Maker Tools: PSD export is now available on items without a TMDB match.
- TheTVDB: added as a second image source — configure an API key (PIN only needed for subscriber keys) in Settings, browse TheTVDB images in the maker gallery, and use TheTVDB as a source in the Artwork Finder.
- Artwork Finder: a new Maker Tools tab to browse artwork, square-crop images, and batch-pull logos/backgrounds/squareart into an IDarr scope.
- Maker Tools: TV season counts and season lists now come from TheTVDB when a key is configured, matching Sonarr's numbering; TMDB remains the fallback.
- Community Requests: warnings when requesting an item that already has a request in the same style, plus closed gaps in style handling.
- Setup Wizard: artwork storage path and TheTVDB API key steps.
- Sidebar: restored customization options for the mobile drawer layout.

### Changed
- Poster Manager is now the Asset Manager, with artwork priority and artwork unmatched controls alongside the existing poster tabs.
- Maker Tools: updated default CL2K and MM2K PSD templates with current season years.
- UI: unified toolbar, subtab, and metadata-attribution styling across pages for a more consistent look. Reworked various Maker Tools page layouts.
- Logging: improvements to logging tags and logging format.
- Dependencies: updated the full stack: Python 3.13 base image, Node 24, React 19, psd-tools 1.17, and all other backend/frontend dependencies to latest.

### Fixed
- Community Requests: poster uploads to Discord no longer truncate filenames at semicolons. Special character handling improved.
- Community Requests: Discord sign-in state at page load fixed; removing the logged-out flash on page load.
- Community Lists: season lists now merge into their show items.
- Settings: Plex library configs are re-fetched after a bulk save so renamed instances keep their migrated selections.
- Setup: unchanged Plex library configs are no longer re-saved on every setup pass, and newly detected libraries are auto-configured.
- Photopea: tab titles now self-heal for documents opened by URL.
- Photopea Plugin: the layer panel now refreshes when switching between CL2K and MM2K exports of the same title, instead of staying stale until the plugin was reopened.
- IDarr: drive not found warning correctly disappears after filepath change.

## [0.11.1] - 2026-07-19
### Added
- Photopea Plugin: batch export now supports year ranges, along with UI improvements.

### Fixed
- Border Replacer: Plex rule matching now correctly includes collections.
- Maker Tools: PSD exports now correctly handle non-Latin-1 characters.
- Workflow: asset cleanup now only runs when the renamer is enabled in the workflow.
- IDarr: artwork drives now correctly scan nested folders when determining item changes so auto sync is not skipped.

## [0.11.0] - 2026-07-11
### Added
- Workflow: create, save, and schedule multiple workflows.
- Dashboard & Sidebar: stop or cancel a running job.
- Maker Tools: posters can be tagged for PSD export with season and main poster titles.
- Photopea Plugin: added batch processing tools in the plugin. Uses tags from Maker Tools PSD export to ease poster creation.
- Maker Tools: Photopea standalone plugin for outside app poster creation tools. Install at <https://dweagle.github.io/posterflow/photopea-posterflow/index.html>

### Fixed
- Drives: local-only drive sync now correctly detects new files.
- Maker Tools: fixed the "use existing PSD" modal button layout.

## [0.10.4] - 2026-07-08
### Added
- Google Drives: added the füsen CL2K drive. Don't forget to add to your priority list after subscribing if you use it!

### Changed
- Border Replacer: removed the "skip run outside holiday" option.

### Fixed
- Community Lists: style tags on submitted list items are now normalized in Supabase for consistent CL2K/MM2K handling.
- Poster matching: series now match correctly when the asset name has no TVDB ID and the Arr IMDb ID is incorrect.

## [0.10.3] - 2026-07-07
### Added
- Border Replacer: main border style now has a remove borders option as well as a configurable border width setting for main border replacement.
- Maker Tools: PSD exports now support the MM2K style, with a bundled default MM2K template. MM2K poster/PSD paths can be configured separately from CL2K style settings. The Photopea plugin supports the MM2K PSD's layer structure for easy export.
- Community Requests: MM2K requests/lists can be filtered out by makers.

### Changed
- Community Requests: lists created through the Unmatched Assets path now require CL2K/MM2K style selection. Modals now have a style toggle that is stored in the browser's local storage so the preferred style can be autofilled on future requests and list creation.

### Fixed
- Settings: newly detected Plex libraries are no longer auto-selected — they appear unchecked in Settings → Media Servers and must be enabled and saved before they're used across the app.

## [0.10.2] - 2026-07-06
### Changed
- Border Replacer: reworked the Plex Rules UI to be more user-friendly.
- Border Replacer: border removal now adjusts trimming to better handle narrower borders.
- Poster Search: improved query normalization and filtering for more accurate results.
- Poster availability: posters now track a TMDB ID (extracted from filenames) for faster/more reliable availability checks on maker cards.

## [0.10.1] - 2026-07-05
### Fixed
- Discord Auth: token decoding now falls back to Latin1 for older tokens

## [0.10.0] - 2026-07-05
### Added
- Border Replacer: Plex-based border rules — target posters by Plex label, genre, or collection, with per-item include/except/skip overrides.
- Border Replacer: new border styles — gradient bands, image-overlay frames, a dark inner glow / border-color fade, and holiday frames.
- Border Replacer: new border rules receive incremental tracking and reprocesses only the items whose applicable rule changed, instead of resetting every poster when Plex metadata shifts.

### Fixed
- Discord Auth: token decoding now correctly handles UTF-8 characters (e.g. non-ASCII usernames).

## [0.9.8] - 2026-07-03
### Changed
- Community Requests: the maker "Claimed" filter now also includes open (unclaimed) requests and persists across navigation and page reloads.

## [0.9.7] - 2026-07-03
### Fixed
- Community Lists: search now runs in a Postgres function, fixing 400 errors and UI freezes on heavier searches.
- Community Lists: in-drive availability is now checked only for newly loaded items, avoiding redundant lookups.

## [0.9.6] - 2026-07-03
### Added
- Community Lists/Requests: now refresh automatically when the browser tab regains focus.

### Changed
- Performance: added a composite database index on posters so unprocessed-poster counts on drive cards resolve faster.

### Fixed
- Community Lists: resolved errors when applying heavy "Wanted by" filters.
- Community Lists: the owners count now paginates instead of being truncated at 1000 rows.
- Community Lists/Requests: added an ID tiebreaker so paginated results no longer overlap or repeat across pages.

## [0.9.5] - 2026-07-02
### Fixed
- Performance: synchronous API endpoints that were declared `async def` are now plain `def`, so their blocking database/filesystem work no longer stalls the single-worker event loop and freezes the app.

## [0.9.4] - 2026-06-28
### Fixed
- Unmatched Assets/Poster Style: feat: enhance TMDB search to resolve titles by ID and pin exact matches to results.
- Community Lists - clarify removal logic for wanter and Supabase server owner

## [0.9.3] - 2026-06-27
### Added
- Maker Tools: a new Unmatched tab with TMDB search cards for managing your own library items that are missing posters.
- Community Lists: sort controls (type pills, sort field, direction) in the Create List picker.
- Google Drives: a toast reminder to add subscribed drives to your priority list.

### Changed
- Community Lists: filtering and sorting improvements.
- Poster Manager: poster-style views now read "N posters across M titles" to clearly separate poster totals from grouped title counts.
- Maker Tools: simplified Apple TV poster search and removed the popup region selection.
- Google Drives: updated the MajorGiant drive description to reflect its broader catalog of films.

### Fixed
- Community Lists: the search bar no longer disappears when a search returns no results (which also reset "available in drives" stats to null).
- Community Lists: the Create List modal now starts with no items selected.
- Maker Tools: improved PSD export conflict handling for TMDB IDs and overwrite logic.
- Maker Tools: fixed JPG filename generation in the Photopea plugin export.
- UI: layout polish across the Unmatched, Poster Style, and List modals — equal-width cards with consistent headers, buttons that wrap on narrow screens, fixed-height modals with internal scrolling, and a shorter sort dropdown.

## [0.9.2] - 2026-06-25

### Fixed
- Logging: TMDB 404 errors when no poster is available for items in request cards, etc. no longer spam system logs.
- Community Lists: list items added from the Poster Style Modal correctly reconcile when added to a drive when the user runs a workflow.
- GDrives: disabled drive syncing for community drives is now respected by workflow syncs
- Gdrives: counts for drive cards updated correctly after a single drive sync or reload.
- Maker Monitor: side bar counts update after Monitor runs
 
## [0.9.1] - 2026-06-24
### Added
- Community Lists: a Create List picker to publish a chosen subset of items instead of the whole list.
- Community Lists: shared lists now sync between requests and lists, with reconciliation to keep the two consistent.
- Monitor: integrated the TMDB Maker Card into series/discover items.
- Poster Manager: touch-drag support for reordering drive cards on the Priority tab (mobile devices).
- Google Drives: added the MajorGiant drive.
- Community Lists: Plex collections are now enriched with TMDB data so unmatched-assets and poster-style requests get correct naming in lists.

### Changed
- Community Requests: the community count poll now pauses while the tab is idle and refreshes on return, reducing calls to the Supabase server.
- Community Requests: improved sorting and handling of list items.
- Maker Search: the Unmatched and Poster Style modals now open Maker Tools in a new browser tab.

### Fixed
- Asset Cleanup: Arr media with unknown years is no longer treated as orphaned during cleanup.
- Maker Tools: the Photopea plugin icon is now inlined to prevent mixed-content issues and improve loading.

## [0.9.0] - 2026-06-22
### Added
- Community Lists: a new "Lists" tab on the Community Requests page where makers can publish their unmatched assets and poster-style fallback lists as a shared worklist that other makers can claim and complete — no per-item Discord thread. Lists can be published through the Unmatched Assets and Poster Style Modals. List cards reuse the existing request card UI and maker tooling.
- Unmatched: stat cards and Unmatched/Poster Style modals now show per-item community status indicators - an orange "in progress" badge for items claimed in the community, and a green "made" checkmark for completed ones to show the progress of requests already underway.
- Unmatched/Poster Style: a red "M" badge to indicate items that are missing or not yet downloaded in Sonarr/Radarr but hold the 'released' status.
- Maker Tools: in-place drive poster search directly from TMDB maker cards via a new search modal.
- Maker Tools/Requests: TMDB cards now show a Miniseries badge based on the show's series type.
- Maker Monitor: sidebar badge showing the count of monitored items needing posters from the last scan.

### Changed
- IDarr / Maker Monitor: added a TMDB circuit breaker that backs off after consecutive failures, with clearer error logging and toast messages.
- Plex Upload: removed Clear Duplicate Lock Movie/TV dropdown for easier searching of upload locks.  Input field empties after clearing a lock.
- Community Requests: a card's TMDB image gallery now auto-closes when the item is completed.

### Fixed
- Google Drives: drive description tooltips no longer overflow off-screen on the GDrives page.

### Security/Requirements
- Dependencies: patched frontend and backend security advisories (axios, react-router, vite, vitest, starlette, python-multipart, pydantic-settings).
- Updated requirements

## [0.8.6] - 2026-06-18
### Changed
- Style Usage/Unmatched Assets: request modals now allow grouping by All/Movies/Shows/Collections with sorting options instead of random order.
- GDrives: descriptions for drives refined.
- Workflow: logging now includes per-step summaries. 
- IDarr: the manual resolve dropdown now collapses and clears its search text after resolving.

### Fixed
- Community Requests: poster uploads to Discord now validate file signatures and retry on failure for more reliable posting.
- IDarr: logo previews now show the checkered transparency background correctly for all supported transparent file types.
- IDarr: further improvements to prevent cross-type contamination during matching/renaming.

## [0.8.5] - 2026-06-16
### Added
- Community Requests: poster style (CL2K or MM2K) when submitting a request is now required.
- Community Requests: an "All / My Requests" filter, separate from the status filter, to show only your own requests.
- Community Requests: sidebar badges — poster makers see the count of pending (unclaimed) requests; requesters see their own pending and in-progress counts only.
- Maker Tools: a Photopea plugin for PosterFlow to manage seasons and specials directly within the Photopea editor. Removed wrapper to improve performance and not intefere with Photopeas functions.
- Google Drives: the drive info popup now links to the Google Drives and shows a short description of each.

### Changed
- Unmatched Assets: Arr items that have an in-cinema status are usually ignored on unmatched asset stats. If an item still carries a non-released status, but is in the users library and missing a poster, it no longer is left out of the unmaatched stats. (Duke's support issue)
- Poster Renamer: prunes stale symlinks and uses a more reliable file-copy process. (seks' support issue)
- Drives: removed the redundant tooltip on the drive ID info buttons for a cleaner look.

### Fixed
- Maker Tools: PSD filename validation now allows embedded dots and strips leading dots.
- Sync: more accurate progress reporting during the rclone listing phase.
- Dashboard: Drive/poster statistics now show total counts correctly.

### Security
- Community Requests: submissions now require a verified Discord token. The server derives the requester's identity from the token instead of a client-supplied ID, enforces per-account and per-IP daily limits, and direct anonymous access to the submission database functions is revoked. May require user to sign back in with Discord after update.

## [0.8.4] - 2026-06-13
### Fixed
- IDarr: fixed ID collision issue on items with same cross-media ids
- Dashboard: the recently-synced carousel and unmatched stats now correctly refresh
- Maker-Tools: Poster export settings now save correctly
- Community Requests: New Request button no longer overflows out of the card on narrow screens.

## [0.8.3] - 2026-06-13
### Fixed
- Community Requests: the Complete button now appears immediately after claiming a request, instead of only after a page refresh.

## [0.8.2] - 2026-06-13
### Added
- Poster Manager: asset cleanup that removes asset/tmp folder items not matching any Sonarr, Radarr, or Plex item, with toggles on the Workflow and Poster Renamer pages.
- Maker Tools: configurable server-side image export folder for PSD exports, plus a new Photopea editor wrapper for in-app PSD editing and image exporting.

### Changed
- Community Requests: claiming a request that is already claimed now shows a claim-conflict modal instead of failing silently.
- Plex Upload: clarified the sync-drives option wording in the settings UI.

## [0.8.1] - 2026-06-11
### Added
- Plex Upload: track Plex rating keys to detect items that were removed and re-added, triggering a fresh upload; clearer logging throughout the upload process.

### Changed
- Maker Tools: improved PSD export conflict detection and handling of existing files.
- Maker Tools: export buttons are now available without first selecting an image.
- Maker Tools: TMDB origin-country auto-selects in Ben Dodson search
- Plex Upload: limit ARR availability checks to the relevant instance scope, eliminating wasted API calls.

### Fixed
- Plex Upload: handle expected-edition changes so edition-change upgrades trigger a re-upload.
- Maker Tools: trim or remove ID tags in Photopea tab names to respect the 50-character tab-name limit (filenames are unaffected).

## [0.8.0] - 2026-06-09
### Added
- Plex Upload: per-instance library routing — map each Radarr/Sonarr instance to the specific Plex libraries it feeds, configured in a new "Library Targeting" editor. Each instance gets its own webhook URL (ending in `&instance=`) so events are attributed correctly; unmapped instances continue uploading to all selected libraries.
- Plex Upload: webhook token generation and validation so inbound Radarr/Sonarr webhooks can be authenticated when an app password is set.
- IDarr: asset (logos, backgrounds, and squareart) and PSD drive support with a new resolver workflow and accompanying UI.  Improved and precise matching without season hints for logos and PSDs.
- Maker Tools: PSD export now includes TMDB, TVDB, and IMDb tags in file names, with improved filename handling.
- Border Replacer: configurable season border width independent of the main poster.

### Changed
- Plex Upload: webhook duplicate detection is now scoped per Radarr/Sonarr instance and keyed by external ID (TMDB/TVDB/IMDb). Two instances importing the same title no longer suppress each other, and different titles sharing a name/year no longer collide.
- Plex Upload: the library override and per-instance routing are consolidated into a single Library Targeting modal to keep the settings page compact.
- Plex Upload: scan-lag webhook retries now only re-query Plex instead of reconnecting to every Radarr/Sonarr instance on each attempt.
- Plex Upload: ID-matched candidates are now filtered by year when a year is provided, and year discrepancies (Arr path vs Plex media path) on ID-matched uploads are handled with Discord notifications.
-Plex Upload: Single item upload now indexes single instead of a full library index
- Sync: rclone sync folders are now restricted to poster/PSD file types and enforce a maximum file size.

### Fixed
- IDarr: matching and cache fixes
- Unmatched Assets: collections input now supports newline separation.
- Security: Plex upload no longer fails with password set.

## [0.7.5] - 2026-06-06
### Fixed
- Plex Upload: improved year handling and folder resolution for more accurate library matching

## [0.7.4] - 2026-06-05
### Fixed
- Auth: image preview paths are no longer blocked when user has password authentification set up.
- Poster Renamer: asset merging correctly sorts by source priority when assets with different match to media

## [0.7.3] - 2026-06-05
### Fixed
- Plex Upload: Season poster borders setting not applying during Plex Upload webhook

## [0.7.2] - 2026-06-05
### Added
- Database: improved pruning logic for orphaned and stale records

### Fixed
- Discord Notifications: correct variable now used for ping targets

## [0.7.1] - 2026-06-03
### Added
- Docker images are now tagged with the release version number in addition to branch tags
- Docker images are now published to GitHub Container Registry (GHCR) alongside Docker Hub

### Fixed
- Dashboard: schedule popover no longer appears squished


## [0.7.0] - 2026-06-03
### Added
- Border Replacer: season posters can now have their own border settings independent of the main series poster
- Maker Tools: PSD export in TMDB Search configuration now has a toggle to resize/fit poster to border edge.
- Community Requests: new request submission modal with updated UI; 'person' media type is now supported for poster requests and TMDB searches
- Community Requests: Discord threads can now be closed via an in app Archive action button on the users request card that closes and locks the thread
- Community Requests: Users can now optionally ping a specific poster maker on Discord when requesting a poster that might belong to their existing poster sets.
- Border Replacer: `dest_file_mtime` is now tracked per poster to prevent assets from being skipped incorrectly on subsequent border replacer runs if files were changed outside of app

### Fixed
- IDarr: Run & Sync logic further improved
- Community Requests: layout now wraps correctly on narrow screens
- Setup Wizard: indentation corrected
- Community Requests: IDarr toggle for drag and drop option now saves its state correctly.

## [0.6.7] - 2026-06-01
### Fixed
- Database: switched SQLAlchemy engine to NullPool to prevent connection pool exhaustion with SQLite — resolves WebSocket crashes and errors during TMDB searches and Community Requests image loading
- Community Requests: fixed request info panel overflow caused by flex layout
- Drives: clearing the custom sync path field now correctly saves an empty value instead of retaining the previous path
- Drives: null values for custom path are now handled correctly in the drive update function

## [0.6.6] - 2026-05-31
### Added
- Community Requests: request cards now show an inline TMDB info panel for poster maker roles, visible between the request info and action buttons — no need to navigate away to look up metadata

### Fixed
- Community Requests: requests are now sorted by prioritizing active statuses.  Pending and In-Progress always on top for Active filter.
- Poster Manager: titles with unsafe characters are now sanitized before TMDB poster availability checks
- Plex Upload: full library index fallback now correctly triggers after the final retry attempt
- Plex Upload: settings UI now shows a warning about the dependency between Plex Upload and the border replacer setting
- Settings: TMDB API key info links now navigate to Settings → General instead of the last visited settings tab
- Arr integrations: error handling added for JSON decode failures in Sonarr and Radarr connection tests
- Setup: OAuth configuration instructions updated to better match the current Google Cloud console UI

## [0.6.5] - 2026-05-29
### Added
- Plex Upload: webhook upload jobs now build a minimal Plex index scoped to the incoming item (via GUID/title search) instead of scanning the full library, making webhook-triggered uploads significantly faster

### Fixed
- Setup: rclone token management improved and setup instructions updated
- Poster Renamer / IDarr: titles containing slashes are now normalized correctly during TMDB lookups and IDarr processing

## [0.6.4] - 2026-05-28
### Fixed
- Maker Tools: Monitor shows now include the correct year in search results
- Community Requests: file upload now uses batch processing with per-file status updates for more reliable handling
- IDarr: Run & Sync toggle now correctly saves configuration settings on change
- Poster Renamer: Manual injection now correctly includes the year in folder name so unmatched assets can resolve

## [0.6.3] - 2026-05-27
### Fixed
- Poster Manager: asset-to-media matching no longer cross-contaminates movie and TV candidates when resolving by TMDB ID

## [0.6.2] - 2026-05-27
### Added
- Setup Wizard: Plex instance library selection now appears in the setup step for new users.
- Maker Tools: Multiple logos can be selected for psd export; logo card previews and expanded views now show a checkerboard background for easier viewing of transparent logos
- Community Requests: request list filter now includes an 'active' status option.  'all' now shows all items correctly.

### Fixed
- Maker Tools: TMDB Search poster availability check no longer gives false positives
- Unmatched Assets: Searching unmatched items with region tags (e.g. NL, US) no longer limiting TMDB results
- Poster Manager: manually added media entries now match to the correct media type
- Maker Tools: Apple TV search link now includes media type in query parameters so results return only movies or TV shows
- Community Requests: total request count and feature toggle now display on the same row

## [0.6.1] - 2026-05-27
### Added
- Poster Manager: new Manual Media Management panel — add, list, and delete manual media entries that are integrated directly into the poster renaming service
- IDarr: last sync timestamp is now tracked per personal sync to improve the sync-after-IDarr-run gate
- Community Requests: Discord `/archive` slash command locks and archives a request thread when a request is closed out

### Fixed
- Community Requests: style and genre tags were missing from Discord thread messages

## [0.6.0] - 2026-05-26
### Added
- IDarr Workflow Integration: IDarr can now be enabled as the first step in the Poster Manager workflow — posters are processed and renamed through IDarr before syncing; includes inline personal sync and scope selection.  This feature is hidden by default for users.  Poster makers can turn this on in IDarr settings.
- Sidebar: nav items can now be reordered via drag-and-drop to customize the sidebar layout
- Job Logs: log cards now show job ID and date instead of log name for quicker identification

### Fixed
- IDarr: TVDB ID assignment refined to prevent ID contamination across movie and TV assets with identical name and year (e.g. LEGO MARVEL Super Heroes Maximum Overload (2013))

### Changed
- Header icons updated with a new layout and additional links to include Discord and Github Wiki
- Run & Sync - Force Sync even without name changes after IDarr run is now global setting and affects quick add, workflow, and Run & Sync.  Can be overridden in scheduled runs.

## [0.5.3] - 2026-05-24
### Added
- Community Requests: makers can now upload poster images directly from the Community Requests page via an IDarr quick-add toggle

### Fixed
- Community Requests: Discord thread completion message now pings requester correctly
- Search indexing: ampersands in titles are now normalized for more consistent matching
- Plex Upload: season label formatting corrected; series bootstrap now logs a reason when triggered
- Plex Upload: default upload delay now initializes correctly in the settings UI

## [0.5.2] - 2026-05-24
### Added
- Maker Tools: TMDB Search poster availability check — each search result now shows a visual indicator when a poster image is available in synced drives (only searches synced drives in the database)

### Fixed
- Plex Upload: show title normalization improved to correctly handle multiple missing seasons and episodes
- IDarr: uploading a file that already exists now archives the existing file to a duplicates directory instead of silently adding numbers to file names
- Flow / Unmatched Assets: collections missing count is now included in Discord job summary notifications

## [0.5.1] - 2026-05-23
### Added
- Community Requests: sidebar badge now shows the count of pending community poster requests
- Community Requests: Discord users will be pinged when their request is fulfilled

### Fixed
- Community Requests: Discord thread embeds now update correctly when request status is changed from within the app

## [0.5.0] - 2026-05-22
### Added
- Community Poster Requests: new Supabase-backed workflow for submitting and fulfilling poster requests via Discord — community members can now submit requests through Unmatched Assets; a Supabase webhook opens a Discord forum thread with Claim/Complete, etc. buttons; makers authenticate via Discord OAuth2, upload finished posters, and update request status in app, with all actions reflected in the Discord thread
- Settings: delete schedule now shows a confirmation modal before removing the schedule

### Fixed
- Maker Tools: TMDB search button label corrected from "TMDB" to "Maker" on the Monitor pages

### Requirements
- `starlette` 0.52.1 → 1.0.1
- `fastapi` 0.129.0 → 0.136.1 (required for starlette ≥ 1.0)
- `cairosvg` 2.7.1 → 2.9.0

## [0.4.4] - 2026-05-18
### Added
- Maker Tools TMDB Search: SVG poster images from TMDB are now automatically converted to PNG before display and download.
### Fixed
- Maker Tools: Photopea **File→Save / Ctrl+S** now correctly returns the save script in the response so the PSD is written to disk on a successful save.  When closing the tab it still prompted/warned that file wasn't saved.
- Setup: updated Google Cloud project setup instructions to match current Google Cloud console UI

## [0.4.3] - 2026-05-17
### Added
- IDarr: file upload now accepts `.psd` files in addition to `.jpg`, `.jpeg`, `.png`, and `.webp`

### Fixed
- Maker Tools: Photopea **File→Save / Ctrl+S** now works when opening an exported PSD — the hash config was missing the `server.url` directive.

## [0.4.2] - 2026-05-17
### Added
- Maker Tools: new **PSD Export** tools included on TMDB Search page — configure a PSD template path and output folder; toggle poster, backdrop, and logo layers per item; confirm overwrites via modal before writing; a default `default_template.psd` based on the community template is bundled for quick use.
- Maker Tools TMDB Search configuration button: new PSD export folder and template path settings fields; users may have to add new mount in docker config for PSD file location if desired.
- Maker Tool TMDB Search: Photopea integration - Users can toggle settings to allow PSDs to automatically open a new Photopea tab in their browser for PSD export/editing. Photoshop cannot be configured due to limitations of PosterFlow running in a Docker container.
- Maker Tools TMDB Search Button: Added buttons in Monitor Series/Discovery that will search items on the TMDB Search tab for quick workflow. Buttons are also available in Unmatched Assets and Poster Style modals.

### Fixed
- WebSocket: improved shutdown handling so in-flight connections are closed cleanly when the server stops
- Exception handling: consistent logging of unexpected exceptions across jobs, scheduler, queue, modules, and services

## [0.4.1] - 2026-05-15
### Added
- TMDB Search: Copy Title button now copies the title with year in parentheses e.g. `Breaking Bad (2008)`

## [0.4.0] - 2026-05-15
### Added
- Maker Tools: new **TMDB Search** tab — search movies, TV shows, and collections by name (with optional year filter); browse TMDB and Apple TV poster images per result including season-level images for TV; copy TMDB/IMDB/TVDB IDs and poster URLs directly from results
- Sidebar: Idarr nav item now accepts drag-and-drop file uploads — drop poster files directly onto the IDarr sidebar link to queue them for IDarr processing without navigating away; also supports a drive picker fallback if not in local page storage; IDarr page refreshes automatically on completion

### Fixed
- Unmatched Assets: titles containing `&` or `&amp;` now normalize correctly so "Title & Title" matches an on-disk folder named "Title and Title"
- Unmatched Assets: fixed a key mismatch (`normalized_folder` vs `normalized_folder_title`) that caused the normalized-folder fallback in `is_match` to always return `None`
- Sidebar: overflow and release notes popover positioning corrected for improved visibility.  Release notes popover was clipped after changes made to improve small screen viewing in last update.

### Changed
- Bumped `python-multipart` 0.0.22 → 0.0.27
- Bumped `Pillow` 12.1.1 → 12.2.0

## [0.3.0] - 2026-05-13
### Added
- Poster Manager: TMDB search results in the Unmatched Assets modal and Poster Style fallback modal now include a copy title button.

### Changed
- UI: app-wide responsive layout refactor — all major pages (Dashboard, GDrives, IDarr, Logs, Maker Tools, Settings, Poster Manager) and the Sidebar now adapt cleanly to narrow screens
- Poster Manager: tabs and inner components (Flow, Renamer, Border, Unmatched, Priority, Settings) refactored with a shared Toolbar component for consistent narrow-screen layout
- Poster Manager: TMDB link row shows the full URL with Open / Copy / Title action buttons alongside it.  Buttons wrap to next line on narrow screens.

## [0.2.14] - 2026-05-12
### Fixed
- Plex Upload: fixed a race condition where a season pack webhook fired before Plex finished scanning the season folder — the show would match in Plex but the season entry didn't exist yet, causing the job to exit silently with no upload; the job now retries until the season appears

## [0.2.13] - 2026-05-10
### Changed
- Plex Upload: file mtime is now stored in upload records — a fast `stat()` check skips the sha256 file read for unchanged posters, eliminating multi-GB page cache accumulation on large upload runs
- Plex Upload: page cache is evicted after each poster is uploaded so memory pressure stays low throughout the job
- Border Replacer / Poster Renamer: page cache is evicted after PIL reads each image file, reducing residual memory after large batches
- Plex Upload / Poster Sync: stale record pruning now queries only the columns needed and deletes in a single batch instead of row-by-row

## [0.2.12] - 2026-05-09
### Added
- IDarr: new **Force Sync** option — when enabled, the drive sync runs after an IDarr job even if no files were renamed, useful for ensuring the drive is always up to date
- IDarr: **Run and Sync** button and IDarr schedule configuration both support the new force sync flag
- Process names for the API and worker threads are now set via `setproctitle`, making them easier to identify in system process lists

### Changed
- Poster Manager: Top page tabs and Workflow tab page refined for better readability on narrow screens (More narrow screen improvements coming across app.)

## [0.2.11] - 2026-05-08
### Fixed
- Plex Upload: Discord notifications (success and error) are no longer sent when the upload step runs as part of the Poster Manager workflow — only the workflow-level notification fires

## [0.2.10] - 2026-05-08
### Changed
- Memory usage is reduced after large jobs (sync, rename, etc.) by releasing freed memory back to the OS when a job finishes
- Rclone output is no longer buffered in full during syncs, reducing peak memory during large transfers
- Log viewer no longer reads the entire log file on connect — only the last 200 KB is loaded

### Fixed
- Plex Upload: internal caches are now cleared at the end of every upload job so stale data doesn't carry over into the next run

## [0.2.9] - 2026-05-07
### Added
- IDarr: **Sync Folder** input now shows an info tooltip explaining that an absolute container-side path is required (e.g. `/config/idarr/sync/cl2k`), preventing silent failures from relative paths

### Fixed
- IDarr: file upload endpoint now returns a clear HTTP 400 error with an actionable message when the sync folder cannot be created or accessed (e.g. bad path, permission denied), instead of crashing with an unhandled exception
- IDarr Runner: TMDB API key is now redacted from error log messages during enrichment failures, preventing accidental key leakage in logs

## [0.2.8] - 2026-05-06
### Added
- Discord Notifications: new **Ping on info** toggle for global and per-feature ping targets — allows pinging on informational notifications separately from success and error
- Discord Notifications: **"What gets sent?"** collapsible disclosure added to each feature row, showing the event types and descriptions for every notification that feature can send
- Discord Notifications: **"How does it work?"** collapsible disclosure on the global webhook section, now includes step-by-step instructions for finding your webhook URL, user IDs, and role IDs
- Discord Notifications: webhook URL and ping target inputs now display side-by-side on wide screens and stack on narrow screens
- Plex Upload: added success Discord notification on full upload completion (movies / shows / seasons / collections uploaded count)
- Plex Upload: added error Discord notification when a full upload job crashes

### Fixed
- IDarr Runner: asset type classification for series now correctly distinguishes between series, seasons, and episodes

## [0.2.7] - 2026-05-05
### Added
- Setup Wizard: added a step for entry of TMDB API key during setup.

### Changed
- Setup Wizard: old steps 4 (Destination) and 5 (Finish) renumbered to 5 and 6 to accommodate the new TMDB step
- Dashboard: poster stats section refactored for improved readability and layout on narrow/small screens
- Dashboard: quick actions and poster coverage cards refactored for better layout on small screens

## [0.2.6] - 2026-05-05
### Added
- Poster Manager Workflow: new **Upload to Plex** step (step 4) — automatically uploads changed posters to Plex after sync, rename, and border replacement complete. Uses hash-based change detection so only new or updated posters are uploaded. Disabled by default.
- Poster Manager Workflow: Plex Upload step now runs before Detect Unmatched Assets (order: Sync → Rename → Border Replacer → Upload to Plex → Detect Unmatched)
- Discord Notifications: new **mention** and **webhook URL** configuration options per notification type, allowing different webhooks and role/user pings for different events
- Settings → Maintenance: database cleanup now shows detailed reasons for each orphaned record, making it easier to understand what will be removed before confirming
- Maker Tools: added description for the **Enable New Releases** discovery option

### Fixed
- IDarr: sidebar pending count now updates correctly after items are resolved
- Sidebar: release notes display and version tracking improvements — changelog is fetched from the backend and the "what's new" badge is cleared after viewing

## [0.2.5] - 2026-05-04
### Changed
- Priority tab: style usage stats now treat the first MM2K or CL2K drive in the priority list as the preferred style, so a custom drive at the top of the list no longer hijacks the preferred/fallback framing
- Priority tab: fallback cards are now limited to MM2K and CL2K only — custom drive fallback entries are intentional overrides and no longer shown as a separate card
- Priority tab: style badge widths in the bar chart are now fixed so all bars start at the same horizontal position regardless of label length (e.g. "CUSTOM" vs "MM2K")

## [0.2.4] - 2026-05-04
### Added
- Poster Manager: style usage statistics — after each rename run, a per-style breakdown of how many posters came from each drive style is stored and surfaced in the Priority tab on the Poster Manager page
- Poster Manager: **Style Usage** modal showing poster counts and fallback item lists per drive style, accessible from the Priority tab
- Poster Manager: download button for the missing posters list on Priority tab

### Fixed
- TMDB search: trailing `(YYYY)` is now stripped from the title when a year is also supplied separately, preventing double-year searches for shows with a year in their name in Sonarr/Radarr (e.g. "INVINCIBLE (2021)" + year 2021)
- Various: added log warnings when TMDB API key is missing in IDarr, Jobs, Maker Tools, and Poster Manager modules instead of silently failing

## [0.2.3] - 2026-05-04
### Fixed
- IDarr: TMDB API key was not being injected into the job config when starting a run via the API or scheduler, causing all IDarr jobs to fail with "TMDB API key is required" after the 0.2.1 consolidation

## [0.2.2] - 2026-05-03
### Fixed
- Poster Renamer: `tmp/` staging directory is now created with `exist_ok=True`, preventing a `FileNotFoundError` when the destination is an externally mounted Docker volume
- Poster Renamer: plain copy fallback (tmp → destination) now runs when border replacer is enabled but fails or is misconfigured, instead of silently leaving files in the staging folder
- Unmatched Assets: stale stats cache is now cleared when the destination directory is missing, so the UI reflects the actual state instead of showing outdated data
- Unmatched Assets: empty stats are now saved to the database when no asset files are found (e.g. folder was deleted), preventing a forever-cached non-empty result
- Frontend: unmatched stats now refresh when an unmatched/workflow job transitions to `failed` (previously only refreshed on `completed`)

## [0.2.1] - 2026-05-03
### Added
- Settings → General: new **API Keys** section for centralised TMDB API key configuration

### Changed
- TMDB API key consolidated from IDarr config and Unmatched Assets into a single global setting; existing keys are auto-migrated on upgrade
- IDarr and Unmatched Assets pages now link to Settings → General → API Keys instead of providing their own key fields

## [0.2.0] - 2026-05-03
### Added
- IDarr: "Auto-Upload to GDrive after Rename" toggle in Quick Add Files card — dependent on Auto-Rename toggle, persisted to database
- IDarr: sidebar badge showing count of pending matches requiring attention
- IDarr: toast notification when an IDarr job completes and pending matches are found
- IDarr: pending matches list auto-refreshes when an IDarr job completes via WebSocket

## [0.1.9] - 2026-05-02
### Added
- Job logs: live tailing via WebSocket with updated UI components
- Drives: `display_name` field added; `drives.json` moved into repository and scripts updated to use display name to prevent long names from overflowing

### Fixed
- Plex webhook settings: default values set to `true` in API and frontend
- Poster carousel: item width and text overflow handling adjusted

## [0.1.8] - 2026-05-01
### Fixed
- fix: fixed year-based filtering for asset matching in Plex upload process

## [0.1.7] - 2026-04-30
### Added
- Plex upload: new per-upload settings for sync after upload, rename after upload, border replacement after upload, and configurable upload delay

### Fixed
- Modal footer: buttons are now center-aligned for consistent UI across all modals

## [0.1.6] - 2026-04-29
### Added
- Drives: `sync_enabled` flag — per-drive toggle to enable/disable Google Drive rclone sync
- Drives: subscribing to a sync-disabled drive now auto-queues an initial local folder scan to index existing files immediately
- Drive modals: "Sync from Google Drive" checkbox now available for all drives (not just custom), with contextual warnings for community drives
- Database migration: `sync_enabled` column added to `drives` table (existing `manual-` drives automatically set to disabled)

### Changed
- `AddCustomDriveModal`: checkbox logic inverted to `syncEnabled` (opt-in) with updated labels and help text
- `DriveEditModal`: improved info text and added a warning when disabling sync on a non-custom community drive

## [0.1.5] - 2026-04-28
### Added
- Drive cards: tooltip for drive ID with one-click copy functionality
- Settings and Setup Wizard: additional URL configuration guidance for media server settings

### Fixed
- Discord notifications: message formatting optimized to respect character limits and improve readability
- MainLayout: GitHub link position adjusted for better alignment without collision
- Dockerfile: removed unnecessary directory creation that caused permissions issues
- Update check: fixed update notification using github release

### Changed
- API endpoints renamed from `/api/poster-manager` to `/api/posterflow` across backend and frontend
- Setup Wizard: styles updated for improved layout and consistency; welcome message revised

## [0.1.4] - 2026-04-27
### Added
- In-app update check now compares against GitHub Releases instead of commit count, eliminating false update notifications from non-release commits
- Version display simplified to `base.branch` format (e.g. `0.1.4.develop`)

### Fixed
- VERSION file now correctly copied into Docker image, resolving incorrect `0.1.0` version display
- Application shutdown in testing mode no longer uses invalid `return` inside `finally` block

### Changed
- Workflow `BUILD_NUMBER` arg removed as commit count is no longer part of the version string

## [0.1.3] - 2026-04-27
### Added
- Bulk add/remove functionality for drive styles in the Priority tab
- IDarr: deduplicate TV shows missing TVDB IDs by TMDB ID after enrichment
- IDarr: log missing TVDB IDs for TV series after enrichment
- Plex upload: deduplication logic for collections and improved asset merging with ID-based search
- Plex upload: initial setup warning to prevent re-uploads on first run
- Plex upload: gdrive_id added to source context for improved asset filtering
- In-app update notification with release notes popover in sidebar
- CHANGELOG for tracking version history

### Fixed
- Unmatched assets view/search modal success message and close button alignment
- Radarr upgrade handling now clears cache when edition is removed
- Radarr webhook instructions updated to include "On File Upgrade" for import events

### Changed
- Updated frontend dependencies (axios, follow-redirects, postcss, proxy-from-env)

## [0.1.2] - 2026-04-16
### Added
- Poster sync: optimized file scanning and database operations
- Poster daily activity endpoint now uses local time for date boundaries
- Webhook deduplication logic for different seasons
- Separated development dependencies into `requirements-dev.txt`

### Fixed
- Hardened backend reliability and security
- Simplified directory creation in Dockerfile

### Changed
- GDrives: updated unsubscribe button icon and adjusted button colors

## [0.1.1] - 2026-04-08
### Added
- Dashboard: poster filtering and lightbox feature
- Unmatched items modal with "all" category and category badges
- TMDB API key support for unmatched items search
- Clipboard copy with toast notification and non-HTTPS fallback
- Plex upload: fast cache summary for optimized retrieval and improved manual settings handling
- Post-job script hooks with enable/disable logging
- Toast notifications for error handling in drive modals

### Fixed
- Database WAL mode exception handling
- Post-job hook log handlers now properly removed after execution
- Setup wizard layout, save states, and token/secret visibility

### Changed
- Docker Compose and entrypoint refactored for clarity and ownership management

## [0.1.0] - 2026-04-04
### Added
- Initial release of PosterFlow
- Google Drive poster sync via rclone
- Poster Manager with unmatched asset detection
- IDarr metadata enrichment and rename normalization
- Plex Upload integration
- Poster Search
- Maker Tools
- Scheduled sync jobs
- Job queue with live progress via WebSocket
- Discord notifications
- Backup and restore
- Setup wizard
- Dark theme UI
