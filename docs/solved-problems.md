# Solved problems

Problems already fixed that could come back somewhere else. Terms are in [GLOSSARY.md](../GLOSSARY.md). Each entry has at most five lines: what went wrong, the cause, the fix, and what stops it coming back.

## Lock Screen microphone starts used a nonmixing session
- Went wrong: a Lock Screen press did not start listening and blamed another app, while an in-app start worked.
- Cause: a Trigger outside the app starts in the background, and there iOS refuses a session that does not mix with others ([`cannotInterruptOthers`](https://developer.apple.com/documentation/coreaudiotypes/avaudiosession/errorcode/cannotinterruptothers)); intent starts used `.record`. With mixing, the same press works on a locked iPhone.
- Fix: [#118](https://github.com/s10ege/voice-for-terminal/issues/118). Intent starts use `.playAndRecord` with `.mixWithOthers` and `.allowBluetoothA2DP`, which keeps other apps' sound on Bluetooth headphones; other starts keep `.record`. No input is chosen, because `setPreferredInput` could outlast the Dictation. Every failed start deactivates the session.
- Stops it: `AudioRecorderTests`, `DictationCoordinatorTests` and `OfflineMicTestControllerTests` cover the settings per caller, each failed step, the texts and the code shown only in the app. Only a real iPhone shows what iOS allows; see the checks in `ios/README.md`.

## A microphone start refused by the recorder did not say what to do
- Went wrong: a press on the Lock Screen control said only that recording could not start, and the code named no origin or state.
- Cause: the text that sends the user to the app waited for a number from iOS. `AVAudioRecorder.record()` answers only false, also when the mixing session was activated before. Why iOS refuses one start and allows the next is not known.
- Fix: [#136](https://github.com/s10ege/voice-for-terminal/issues/136). A false from `record()` gets one new start after 0.3 seconds. If that fails too, a start from outside the app says to open the app, and the code in the app says where the start came from and what was known.
- Stops it: `DictationStartTests`. Only a real iPhone shows whether the second try helps.

## A tap beside the Stop button opened the app
- Went wrong: on the Lock Screen, a tap on the Live Activity next to **Stop** opened the app instead of stopping.
- Cause: iOS [opens the app](https://developer.apple.com/documentation/activitykit/launching-your-app-from-a-live-activity) for every tap that no button takes, also in a state without a button and in the padding around one.
- Fix: [#143](https://github.com/s10ege/voice-for-terminal/issues/143). The whole banner with its padding is the button. While it sends and after it sent, a second button takes the tap.
- Stops it: `testATapOnTheLiveActivityFitsEveryState` and `LiveActivityUITests`, which taps in the padding.

## A tap on the round widget opened the app and nothing recorded
- Went wrong: a tap opened the app instead of running the widget's button, and the app did not record.
- Cause: the widget had no `widgetURL`, so the app did not know what the tap was for. Apple documents that iOS [opens the app](https://developer.apple.com/documentation/widgetkit/linking-to-specific-app-scenes-from-your-widget-or-live-activity) for a tap outside a widget's button. Whether this tap missed the button is not known.
- Fix: [#136](https://github.com/s10ege/voice-for-terminal/issues/136). The widget has a link of its own beside the button. The app records for it, and a tap that arrives both ways counts as one.
- Stops it: the tests for one tap on the round widget in `DictationStartTests`.

## A rejected request lost its error
- Went wrong: a client uploading a large Clip sometimes saw a dropped connection instead of the 401, 400 or 413 it should have read (Windows CI failed on it).
- Cause: the Receiver replied before reading the body, then closed with bytes unread, which resets the connection and can discard the reply.
- Fix: [#73](https://github.com/s10ege/voice-for-terminal/pull/73) added safe closing; [#83](https://github.com/s10ege/voice-for-terminal/issues/83) replaces it by draining refused, valid HTTP bodies through Tornado up to a fixed deadline without buffering them, then sending the JSON error and closing the connection. The library rejects malformed HTTP.
- Stops it: `VoiceForTerminalHandler.data_received` and `post` in `laptop/voice_for_terminal/server.py`; `test_rejection_reaches_a_client_that_is_still_uploading` covers all application refusals over HTTP and HTTPS.

## Overlapping Dictations lost a Transcript
- Went wrong: two Dictations finishing together pasted the second Transcript twice and never the first.
- Cause: the clipboard write and the paste keystroke of one request ran while another request wrote the clipboard.
- Fix: [#71](https://github.com/s10ege/voice-for-terminal/pull/71). One lock covers the copy and the keystroke on every platform.
- Stops it: `_paste_lock` in `laptop/voice_for_terminal/paste.py`; tests `test_concurrent_wayland_pastes_are_serialized`, `test_macos_concurrent_dictations_do_not_interleave`, `test_overlapping_dictations_each_reach_the_wayland_paste_once`.

## A Clip was pasted late, and again with Send Again
- Went wrong: when a Transcript took longer than the iPhone waited, the app said "Cannot reach Receiver"; the Receiver still pasted later into whatever window was in front, and **Send Again** pasted a second time.
- Cause: the work ran on after its client had left, a repeated request could not be told from a new one, and the app reported every failure after sending as a failure to connect.
- Fix: [#108](https://github.com/s10ege/voice-for-terminal/issues/108). The app names each Clip, the Receiver keeps its result shared until every request using it finishes, and each paste backend checks the connection immediately before invoking the paste command or keystroke. Expiry is checked on lookup and by periodic cleanup; iOS cancellation before a progress callback is an uncertain outcome, not an unreachable Receiver.
- Stops it: `RecentClips` and `_paste_once` in `laptop/voice_for_terminal/server.py`, `UploadProgress` in `ios/VoiceForTerminal/Core/DictationClient.swift`; tests in `laptop/tests/test_one_paste.py` and `ios/VoiceForTerminalTests/UploadProgressTests.swift`.

## A failed paste wrote the Transcript into the log
- Went wrong: on Omarchy, a paste command that failed or timed out put the complete Transcript into the Receiver's log.
- Cause: the Transcript is an argument of that command, and `str()` of Python's `CalledProcessError` and `TimeoutExpired` repeats the whole command; a traceback of the chained error does too.
- Fix: [#98](https://github.com/s10ege/voice-for-terminal/issues/98). Every paste backend reports only the tool and the reason, and raises `PasteError` with `from None`.
- Stops it: `_failure_reason` in `laptop/voice_for_terminal/paste.py`; tests `test_failed_paste_command_names_tool_and_reason_but_not_the_transcript`, `test_failed_windows_paste_names_the_reason_but_not_the_transcript`, `test_failed_omarchy_paste_keeps_the_transcript_out_of_the_log`.

## Windows reported keys as sent that never arrived
- Went wrong: a Dictation into a window run as administrator, or into WSL in the classic console window, could count as pasted although nothing appeared.
- Cause: `SendInput` can report success for keys that Windows drops, and a console in virtual terminal input mode hands Ctrl+V and Shift+Insert to its program.
- Fix: [#124](https://github.com/s10ege/voice-for-terminal/issues/124). Before it sends the keys, the Receiver asks Windows whether the window accepts a message from it, and reads the input mode of a classic console.
- Stops it: `send_chord` in `laptop/voice_for_terminal/win32.py`; tests `test_real_windows_refuses_a_message_to_a_window_with_more_rights` and `test_real_console_of_another_program_tells_who_reads_the_keys`.

## Automatic GPU mode failed when the GPU ran out of memory
- Went wrong: a Dictation failed with 503 on a computer whose GPU was too small for the model.
- Cause: automatic mode picked the GPU and never retried elsewhere.
- Fix: [#72](https://github.com/s10ege/voice-for-terminal/pull/72). In automatic mode only, an out-of-memory error while loading or transcribing frees the GPU model and retries the Clip once on the CPU; a pinned `device = "cuda"` still fails.
- Stops it: the `test_auto_cuda_*` and `test_explicit_cuda_*` tests in `laptop/tests/test_engine.py`.

## install.sh said "ready" while the new service was broken
- Went wrong: the installer reported success although the restarted service had failed to start.
- Cause: it trusted `/health`, which an older Receiver still holding the port kept answering.
- Fix: [#73](https://github.com/s10ege/voice-for-terminal/pull/73). The installer now requires the service itself to be running without restarts, and otherwise fails with a hint and the log command.
- Stops it: `test_health_check_rejects_stale_receiver_answering_while_service_crash_loops` and `test_install_rejects_stale_receiver_while_restarted_service_is_still_loading` in `laptop/tests/test_install_script.py`.

## On Windows, two programs could share the Receiver's port
- Went wrong: a new Receiver could start while a stale one held the port, and the stale one could keep answering.
- Cause: Python's `allow_reuse_address` is harmless on Linux and macOS, but on Windows it lets a second program open a port already in use.
- Fix: [#26](https://github.com/s10ege/voice-for-terminal/issues/26). Tornado sets it only on Linux and macOS, and `install.ps1` accepts `/health` only when the Receiver's own program holds the port.
- Stops it: `VoiceForTerminalServer` in `laptop/voice_for_terminal/server.py`; the taken-port steps of `test_install_upgrade_uninstall_and_purge` in `laptop/tests/test_install_windows.py`.

## install.ps1 kept going after a Windows command failed
- Went wrong: when Windows refused to remove the logon task, the uninstall would still delete the files and report success (found in review).
- Cause: commands that are functions in a PowerShell module, such as `Unregister-ScheduledTask` and `Expand-Archive`, do not see the script's `$ErrorActionPreference = 'Stop'`.
- Fix: [#26](https://github.com/s10ege/voice-for-terminal/issues/26). Such calls pass `-ErrorAction Stop` themselves when a failure must stop the installer.
- Stops it: the refused-uninstall steps of `test_install_upgrade_uninstall_and_purge`, whose fake command also comes from a module.

## The Windows installer judges a program by its exit code
- What it does now: `install.ps1` continues when a program writes to its error output and exits with 0, in every PowerShell host.
- Why this way: `uv` writes its progress there, and Windows PowerShell 5.1 turns it into errors when the host collects it, which `$ErrorActionPreference = 'Stop'` makes fatal.
- Fix: [#107](https://github.com/s10ege/voice-for-terminal/issues/107).
- Stops it: `Invoke-Native` in `install.ps1`, which runs the programs; test `test_the_exit_code_of_a_program_decides_whether_it_failed`.

## An interrupted Windows upgrade starts the Receiver again
- What it does now: after an error or Ctrl+C during an upgrade, `install.ps1` tries to start the installed Receiver again once and says whether the upgrade failed or was interrupted. An interruption during package replacement may leave the Receiver stopped; the installer says so, and the next run rebuilds its environment. Once the start command succeeds, waiting for readiness does not restart the Receiver.
- Why this way: PowerShell runs only `finally` after Ctrl+C, never `catch`, and Ctrl+C can end `uv` a moment before PowerShell, so `finally` waits briefly before it decides which of the two it was.
- Fix: [#107](https://github.com/s10ege/voice-for-terminal/issues/107).
- Stops it: `Install-Receiver` and `Install-ReceiverPackage` in `install.ps1`; tests `test_an_interrupted_upgrade_starts_the_receiver_again` and `test_a_run_after_an_interrupted_package_step_builds_the_environment_again`.

## The Windows installer replaces a program that does not run
- What it does now: a `uv.exe` or private Python that does not start counts as missing and is downloaded again. `uv.exe` gets its final name only after it is unpacked.
- Why this way: PowerShell throws when a program cannot start, so each version check has its own `try`.
- Fix: [#107](https://github.com/s10ege/voice-for-terminal/issues/107).
- Stops it: `Install-Uv` and `Install-ReceiverPackage` in `install.ps1`; tests `test_a_uv_that_does_not_run_is_downloaded_again` and `test_a_private_python_that_does_not_run_is_replaced`.

## The Windows installer handles only the logon task of its own account
- What it does now: `install.ps1` compares the account of the logon task with its own by SID. Installing and uninstalling stop before any change when they differ or the account cannot be read, including when Windows hides the task from a normal window.
- Why this way: a task name exists once per PC, and an account name can be the same for a local and a domain account.
- Fix: [#107](https://github.com/s10ege/voice-for-terminal/issues/107).
- Stops it: `Assert-OwnTask` in `install.ps1`; tests `test_the_logon_task_of_another_account_is_left_alone` and `test_a_real_logon_task_of_another_account_is_left_alone`.

## The Windows installer works the same from any folder
- What it does now: `install.ps1` runs its programs from the user's own folder with `PYTHONSAFEPATH=1`, makes relative `HF_HOME` and `SSL_CERT_*` paths full first, and puts the folder and the environment of the window back at the end.
- Fix: [#107](https://github.com/s10ege/voice-for-terminal/issues/107).
- Stops it: the settings at the end of `install.ps1`; test `test_the_installer_works_the_same_from_any_folder`.

## Limits for connections on the same-Wi-Fi Receiver
- What it does now: the Receiver handles at most `MAX_CONNECTIONS` connections at once, `MAX_CONNECTIONS_PER_ADDRESS` of them from one address other than this computer's own (where Tailscale connects from), and closes extra ones, closes a connection `CONNECTION_TIMEOUT` after it opened unless a Clip was accepted on it (the time starts again with the Transcript), closes any connection that has not finished the secure handshake and request headers within `REQUEST_HEADER_TIMEOUT`, gives refused or non-POST bodies a fixed `LAN_IDLE_TIMEOUT` deadline, and resets that timer on progress only for accepted Clips.
- Fix: [#79](https://github.com/s10ege/voice-for-terminal/pull/79), [#80](https://github.com/s10ege/voice-for-terminal/pull/80), [#105](https://github.com/s10ege/voice-for-terminal/issues/105).
- Stops it: tests in `laptop/tests/test_lan_server.py` (`test_connections_past_the_cap_are_closed_without_starting_more_threads`, `test_slots_are_released_when_connections_close`, `test_unfinished_connections_are_closed_and_their_slots_released`, `test_a_stalled_upload_is_closed_and_its_slot_released`, `test_refused_and_non_post_trickle_is_closed_at_deadline_and_releases_slot`, `test_a_slow_upload_that_keeps_sending_is_not_cut_off`, `test_a_connection_whose_replies_are_not_read_is_closed_and_its_slot_released`, `test_a_connection_that_only_repeats_health_is_closed_and_its_slot_released`, `test_a_slow_dictation_after_a_health_check_outlives_the_connection_deadline`, `test_one_address_leaves_connections_for_others`).

## A client that reads nothing is no clock for when the Receiver closes
- What it does now: the test for unread replies times the close in the Receiver, and expects the client to see the end only once it reads.
- Why this way: when a client that reads nothing hears of a close is up to its system.
- Stops it: `test_a_connection_whose_replies_are_not_read_is_closed_and_its_slot_released` in `laptop/tests/test_lan_server.py`.

## Size of the Receiver's log
- What it does now: each request is one short log line with its status, method and the start of its path, messages from Tornado are plain ASCII, are cut at 200 characters and leave out header values and queries, and on Windows and macOS the log file starts over at `MAX_LOG_BYTES` while the Receiver runs, with one older part beside it.
- Why it is done this way: launchd and the Windows logon task hand the Receiver an open file, so the file is emptied in place; replacing it would leave the Receiver writing to the old one.
- Fix: [#105](https://github.com/s10ege/voice-for-terminal/issues/105).
- Stops it: `_LogHandler`, `_log_request` and `_shorten` in `laptop/voice_for_terminal/server.py`; tests `test_request_log_lines_hold_the_method_status_and_a_short_path`, `test_the_log_stays_small_while_the_receiver_runs`, `test_the_log_stays_small_when_launchd_opened_it`.

## A Live Activity kept timing a Dictation after the app closed
- Went wrong: the Lock Screen could keep showing Recording or Sending after the app stopped.
- Cause: neither phase had a stale date and cleanup waited until the next Dictation.
- Fix: [#109](https://github.com/s10ege/voice-for-terminal/issues/109). Take the list of leftover activities before scheduling cleanup so a Trigger that launches the app cannot lose its new activity. Give each running phase its own deadline.
- Stops it: `LiveActivityManager.init` captures the list synchronously and `testStaleActivityReplacesOnlyRunningPhasesWithInterrupted` checks deadlines and the state used by both widget views.

## iOS async tests flaked on a cold Simulator
- Went wrong: auto-stop unit tests failed on CI only when the Simulator started cold.
- Cause: they waited 2 seconds for work on the main actor, which a cold start can stall for longer.
- Fix: [#66](https://github.com/s10ege/voice-for-terminal/pull/66). Those waits are now 30 seconds; they return as soon as the condition holds.
- Stops it: `SampleClipAudioRecorderTests` also waits 30 seconds; the iOS unit test job checks all unit test sources for timeout arguments and polling defaults below 30 seconds.

## iOS UI tests tapped a row under the home indicator
- Went wrong: the setup UI tests sometimes failed on CI because the Tailscale share sheet did not open.
- Cause: `isHittable` is true for a row with only 2 points on screen, so the tap landed on the home indicator; separately, the first share sheet on a cold Simulator took longer than the 5-second wait.
- Fix: [#94](https://github.com/s10ege/voice-for-terminal/pull/94). The scroll helpers continue until the row is clear of the home indicator or navigation bar, and the share sheet gets 30 seconds to open.
- Stops it: `scrollUntilVisible`, `scrollUpUntilVisible` and `checkTailscaleShare` in `ios/VoiceForTerminalUITests/SetupFlowUITests.swift`. The caption can load after the sheet appears, so it also gets 30 seconds.

## iOS UI tests scrolled past a row
- Went wrong: the Setup Guide UI test passed on some CI runs and failed on others because it could not find a row, such as the computer choice above the Tailscale steps.
- Cause: a default `swipeUp()` moves the list almost a full screen, so a small row can jump from below the screen to above its visible part, and scrolling on only moves it further away.
- Fix: [#95](https://github.com/s10ege/voice-for-terminal/issues/95). The scroll helpers swipe with `.slow`, which moves the list by clearly less than a screen.
- Stops it: `scrollUntilVisible` and `scrollUpUntilVisible` in `ios/VoiceForTerminalUITests/SetupFlowUITests.swift`.

## A UI test took an app that was still in front for one that a tap had opened
- Went wrong: the test for the Lock Screen banner said once that a tap opened the app, while the banner was on the screen.
- Cause: on a new Simulator, XCTest can count the app as in front for a while after the Home button, also when Notification Center covers it. It hears of a new state only while it waits itself, so a loop with `Thread.sleep` reads an old one.
- Fix: [#146](https://github.com/s10ege/voice-for-terminal/issues/146). The test waits with `app.wait(for:)` until the app is behind and checks that before the tap.
- Stops it: `leave` in `ios/VoiceForTerminalUITests/LiveActivityUITests.swift`.

## macOS installer prompt tests stalled at process exit
- Went wrong: the macOS CI job ran into its 30-minute limit on a test that answers the `install.sh` shortcut prompt.
- Cause: the test pseudo-terminal echoed the typed input and nobody read it; [macOS waits for that output to drain](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/kern/kern_exit.c) when a session leader exits, even after SIGKILL.
- Fix: [#88](https://github.com/s10ege/voice-for-terminal/pull/88). The test helper turns echo off, closes the terminal before waiting for exit, and kills the whole process group on timeout.
- Stops it: `_run_with_terminal` in `laptop/tests/test_install_script_macos.py`; test `test_terminal_timeout_stops_installer_children`.

## The newest packages had no wheel for Intel Macs and macOS 13
- Went wrong: the macOS install would have tried to build `cryptography`, `zeroconf` or `av` from source, which needs compilers (found with uv's resolver, not seen on a real Mac).
- Cause: `laptop/pyproject.toml` sets no upper limits, and uv prefers the newest version even when only its source fits the Mac.
- Fix: [#97](https://github.com/s10ege/voice-for-terminal/issues/97). The macOS install passes `--only-binary :all:`, so uv picks the newest version with a wheel; the Receiver itself still installs from its folder with `-e`.
- Stops it: `install_python_package_macos` in `install.sh`; tests `test_macos_install_and_upgrade_never_build_packages_from_source` and `test_macos_without_a_complete_set_of_ready_made_packages_stops_with_one_clear_line`.

## On Windows, Ctrl+Alt is AltGr and types characters on many layouts
- Went wrong: offering a fixed list of `Ctrl+Alt` shortcuts (such as `Ctrl+Alt+V`, `B`, `J`, `Y`, `U`) would collide with characters typed via AltGr on layouts like Turkish F (which types with AltGr on `V`, `B`, `J`, `Y`, `H`, `U` and others).
- Cause: Windows treats `Ctrl+Alt` as `AltGr`, so registering a `Ctrl+Alt` hotkey on a key that produces a character or dead key under AltGr hijacks normal typing.
- Fix: [#63](https://github.com/s10ege/voice-for-terminal/issues/63). `windows_choices` probes every installed layout with `ToUnicodeEx` (with `Ctrl+Alt` held and the keep-state flag) and skips any letter that produces a character or dead key, picking from a long enough candidate list to still offer five safe choices on Turkish F.
- Stops it: `WinHotkeys.types_with_altgr` in `laptop/voice_for_terminal/win32.py`, `windows_choices` in `laptop/voice_for_terminal/hotkey.py`, and tests `test_five_choices_that_type_nothing_with_altgr`, `test_choices_avoid_altgr_characters_of_every_installed_layout`, and `test_real_layouts_keep_paste_keys_and_offer_five_choices` in `laptop/tests/test_hotkey_windows.py`.

## The firewall question uses the terminal
- What it does now: with `ufw` on, the Linux installer asks before opening the Receiver's port. `/dev/tty` is opened separately for writing and reading.
- Fix: [#106](https://github.com/s10ege/voice-for-terminal/issues/106).
- Stops it: `test_question_is_asked_and_answered_on_a_real_terminal` in `laptop/tests/test_firewall.py` and `test_piped_install_asks_before_it_opens_the_ufw_port` in `laptop/tests/test_install_script.py`, both with a real pseudo-terminal.

## Installer updates preserve the working version
- What it does now: `install.sh` keeps the source and virtualenv from before an update until the packages are installed and the Receiver's startup imports succeed. When the packages cannot be installed or loaded in an environment from before the run, it makes that environment anew once. It preserves the private macOS runtime and restores the saved version when installation fails. Pending recovery runs before downloading an update.
- Fix: [#106](https://github.com/s10ege/voice-for-terminal/issues/106).
- Stops it: `begin_update`, `undo_update`, `finish_update` and `ensure_receiver_packages` in `install.sh`; tests `test_macos_pending_update_recovers_before_installation` and the Linux and macOS environment repair tests.

## The installer does not wait without an end at Tailscale
- What it does now: `install.sh` stops `tailscale serve`, and any program it started, after `TAILSCALE_SERVE_TIMEOUT` seconds and goes on to the Pairing QR code for the Wi-Fi.
- Why this way: `tailscale serve` can wait for the user to enable Serve in a browser, and macOS has no `timeout` command, so the Receiver's Python limits it.
- Fix: [#124](https://github.com/s10ege/voice-for-terminal/issues/124).
- Stops it: `start_tailscale_serve` in `install.sh`; test `test_install_goes_on_without_tailscale_when_nobody_enables_serve`.

## Requests to the Receiver on this computer connect directly
- What it does now: the `/health` call in `install.sh` passes `--noproxy '*'`, `install.ps1` passes `-NoProxy` where PowerShell has it, and `client.py`, which the demo uses, has an empty `ProxyHandler`, so all connect directly even when proxy variables are set.
- Fix: [#106](https://github.com/s10ege/voice-for-terminal/issues/106).
- Stops it: `receiver_answers` in `install.sh`, `Test-Health` in `install.ps1` and `_open_directly` in `laptop/voice_for_terminal/client.py`; tests `test_real_curl_against_local_health_endpoint`, `test_requests_to_the_receiver_connect_directly_when_a_proxy_is_set` and `test_the_health_check_connects_directly_when_a_proxy_is_set`.

## The Linux and macOS installer works the same from any folder
- What it does now: `install.sh` continues in the home folder and sets `PYTHONSAFEPATH=1`, so Python and `uv` use only the Receiver's own modules and settings. Relative paths in the variables it knows (its own, and the usual ones of `uv`, `pip` and certificates) still count from the caller's folder, including each entry of package and certificate path lists.
- Fix: [#106](https://github.com/s10ege/voice-for-terminal/issues/106).
- Stops it: `work_from_home_folder` in `install.sh`; tests `test_install_and_uninstall_work_the_same_from_any_folder`, `test_install_works_the_same_from_any_folder`, `test_relative_repository_path_is_read_from_the_folder_the_installer_starts_in` and `test_relative_path_lists_keep_the_callers_folders`.

## macOS can refuse the announcement on the local network
- What it does now: the Receiver sends one empty mDNS packet after it registered its name. When every address refuses it, the log says so and names the setting, instead of "Announced". The installer explains the question on macOS 15 and newer.
- Why this way: macOS asks for Local Network access for a [LaunchAgent](https://developer.apple.com/documentation/technotes/tn3179-understanding-local-network-privacy), and `zeroconf` logs a refused packet but does not raise the error.
- Fix: [#124](https://github.com/s10ege/voice-for-terminal/issues/124).
- Stops it: `_refusal` in `laptop/voice_for_terminal/discovery.py` and `explain_local_network` in `install.sh`; tests `test_the_log_says_when_the_announcement_cannot_be_sent` and `test_macos_15_and_newer_explain_the_local_network_question`.

## An interrupted download of the MLX model is tried again
- What it does now: the Receiver downloads the model before MLX loads it, and tries again every 10 seconds when the network fails. It does not wait for what waiting cannot change: an unknown model, offline mode, a wrong Hugging Face token, or a cache folder that is full or cannot be written.
- Why this way: `hf_xet` reports a full disk only in the text of a `RuntimeError`, and `huggingface_hub` before 2.0 returns a half-downloaded model as complete. Python delivers Ctrl+C to the main thread only, so the download runs there.
- Fix: [#124](https://github.com/s10ege/voice-for-terminal/issues/124).
- Stops it: `_download_mlx_model` in `laptop/voice_for_terminal/transcribe.py`; tests `test_an_interrupted_mlx_download_is_tried_again`, `test_a_download_that_cannot_succeed_still_falls_back` and `test_ctrl_c_reaches_the_mlx_model_download`.

## Pull request text can pick up log lines
- The review pipeline copies live logs into its evidence, so check the pull request description for local details before merging.

## Pairing save errors disappeared behind setup
- Went wrong: Save & Test closed its confirmation after a Keychain failure without explaining why setup stopped.
- Cause: confirmation failures used a Settings-only error while setup displayed connection status.
- Fix: confirmation failures now set the connection status shared by Settings and setup; only successful health checks enable Done.
- Stops it: both screens consume the same `ConnectionStatus`; `SetupFlowTests.testOnlyAConnectedStatusMovesTheFlowOn` covers completion gating for failures and both routes.

## The first connection on the Wi-Fi failed while iOS asked for Local Network
- Went wrong: **Save & Test** could say that the Receiver cannot be reached although the user was about to tap **Allow**.
- Cause: iOS [can refuse a local connection at once](https://developer.apple.com/documentation/technotes/tn3179-understanding-local-network-privacy) while its question is still open.
- Fix: [#125](https://github.com/s10ege/voice-for-terminal/issues/125). The connection test uses `waitsForConnectivity` with a time limit. Uploads do not wait, so Tailscale is still tried quickly.
- Stops it: `waitsForLocalNetwork` in `ios/VoiceForTerminal/Core/CertificatePinning.swift`; test `testOnlyTheConnectionTestWaitsWhileIOSAsksForLocalNetwork`.

## The Dynamic Island never showed a result
- Went wrong: with another app in front, **No speech detected** and **Sent** were not visible.
- Cause: iOS [removes an ended Live Activity from the Dynamic Island at once](https://developer.apple.com/design/human-interface-guidelines/live-activities); only the Lock Screen keeps it.
- Fix: [#125](https://github.com/s10ege/voice-for-terminal/issues/125). The result is an update first, and the activity ends about 4 seconds later while background time is left.
- Stops it: `resultPause` in `ios/VoiceForTerminal/Core/LiveActivityManager.swift`; test `testAResultStaysInTheDynamicIslandForAFewSecondsWhileThereIsTime`.

## On Linux, wl-copy can succeed although nothing can be pasted
- What it does now: the Receiver passes `--type text/plain`, and presses no key when the desktop has no primary selection. The Transcript is then on the clipboard and the Dictation counts as not pasted.
- Why this way: without a type, `wl-copy` guesses one from the first words ("Article", "Pipe to"), and terminals paste only text. Reading the primary selection back works even when programs have no access to it, so the Receiver looks for the device manager they need.
- Fix: [#124](https://github.com/s10ege/voice-for-terminal/issues/124).
- Stops it: `_primary_selection_is_off` in `laptop/voice_for_terminal/paste.py`; tests `test_paste_falls_back_to_wl_copy_both_selections_and_wtype_shift_insert` and `test_without_a_primary_selection_the_text_is_copied_and_no_key_is_pressed`.

## A systemd user service does not know the variables of the shell
- What it does now: `install.sh` writes `HF_HOME` and `HF_HUB_CACHE` into the unit, and the proxy variables into a drop-in in the runtime folder, which is gone after logout because they can hold a password. It leaves out SOCKS proxies, which the model download cannot use.
- Fix: [#124](https://github.com/s10ege/voice-for-terminal/issues/124).
- Stops it: `write_service_environment` in `install.sh`; test `test_the_service_gets_the_model_folder_and_until_logout_the_proxy`.

## A network adapter that comes back is a new one
- What it does now: the Receiver announces itself again when the index of an adapter changed, also with the same address.
- Why this way: the multicast sockets belong to the adapter that was removed.
- Fix: [#124](https://github.com/s10ege/voice-for-terminal/issues/124).
- Stops it: `LanAdvertiser.sync` in `laptop/voice_for_terminal/discovery.py`; test `test_the_same_address_on_a_replugged_adapter_is_announced_from_fresh_sockets`.

## Two Receivers could take the same port on Linux
- What it does now: the Receiver takes its ports before it loads the model, first without `SO_REUSEADDR`, and with it only when that fails, as after a restart.
- Why this way: Linux lets sockets that were bound with this option share a port until one of them listens, also when the option is cleared after the bind.
- Fix: [#124](https://github.com/s10ege/voice-for-terminal/issues/124).
- Stops it: `take_port` in `laptop/voice_for_terminal/server.py`; tests `test_a_port_is_held_while_the_model_is_loading` and `test_a_port_with_connections_from_before_a_restart_is_taken_and_held`.

## Bash terminals could miss voice-qr after installation
- Went wrong: accepting the PATH change covered only login terminals on macOS or non-login terminals on Linux.
- Cause: one startup file cannot cover both Bash modes unless the user's files source each other.
- Fix: add the marked PATH line to `.bashrc` and the first existing Bash login file, defaulting to `.bash_profile`; report any missing lines and remove them all on uninstall.
- Stops it: `laptop/tests/test_install_voice_qr.py` runs both Bash modes with independent startup files, existing login-file precedence, partial setup, reruns and uninstall.

## A .cmd file does not start from PowerShell in every folder
- Went wrong: `voice-qr.cmd` worked in cmd, but not in PowerShell when the account name held something like `%TEMP%`.
- Cause: Windows starts a `.cmd` file from PowerShell with `cmd /c` and its full path, and cmd expands variables in that path before the file runs. Nothing inside the file can prevent it.
- Fix: `voice-qr.exe`, a copy of the pairing program that `uv` made. It holds the full path of its Python, so it works from another folder.
- Stops it: `Install-PairCommand` in `install.ps1`; test `test_voice_qr_runs_in_powershell_and_cmd_whatever_the_account_name`.

## Editing a start file could lose the user's own lines
- Went wrong: the uninstall could drop lines with Latin-1 or NUL bytes from a shell start file, or write back a copy that a full disk had cut short.
- Cause: `grep` treats such a file as binary in a UTF-8 locale, and `|| true` hid its write errors.
- Fix: filter with `LC_ALL=C grep -a`, write back only after exit status 0 or 1, and put the file back when adding the line fails halfway.
- Stops it: `add_start_line`, `put_back_start_file` and `remove_pair_command` in `install.sh`; the byte, full disk and partial write tests in `laptop/tests/test_install_voice_qr.py`.

## The Lock Screen of the Simulator ignores the status bar time
- Went wrong: the App Store picture of the Lock Screen showed the real time, an iOS notification and a question from iOS, although `simctl status_bar override` had set 9:41.
- Cause: the override changes only the status bar; the large clock is the clock of the Mac. A new Simulator also gets a notification from iOS itself.
- Fix: [#114](https://github.com/s10ege/voice-for-terminal/issues/114). The job sets the clock of the Mac shortly before 9:41 for that one test and puts it back; before that minute the test clears notifications and answers the questions whether the app may show Live Activities (**Allow** the first time, **Always Allow** the next).
- Stops it: `test3LockScreen` in `ios/VoiceForTerminalUITests/AppStoreScreenshotTests.swift` fails unless the Lock Screen shows 9:41 and the Live Activity, without a notification or question.
