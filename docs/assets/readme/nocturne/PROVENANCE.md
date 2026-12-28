# Where these pictures come from

TENDRIL Link v0.3.3, build 858, commit `1df4118ca5ee695019c855cbd301d37654027dc7`, APK SHA-256 `8fd73190ebcab61a41158a07df6615adf8d2cbf375be706b5143e550b4979129` (debug-signed candidate), on the Android 15 emulator.
Every picture of Home is from the final build 865, commit `f9147b35570d05d38a596423b24c045c45cd3d38`, APK SHA-256 `4433bc6fe474fef8d4af44d20f785fcee43dce49e97303f5c8ee78a68c5fa094` (journey `nocturne-home-plates`). Between the two builds only Home changed.
Screens are placed unretouched; in the cover the Dossier stands partly behind Home. Sessions, quotas and spend are synthetic; schedules and consumption are computed by the real host code. The pairing screens show two real TENDRIL hosts in Docker, reached over SSH and through a restricted jump account. No private or live machine appears.
The diagram is drawn, not captured. Built by `docs/v033/tools/boards/build.py --readme` in the TENDRIL Link repository.

| Screen | Journey | Verdict | SHA-256 of the raw capture |
|---|---|---|---|
| a00-working.png (Home) | nocturne-home-plates | PASS — 19 expectation(s) held | `fe6832bceab8c3eb782046597bac5201b8f25e71aab8d9a30a960f84b1ae513c` |
| a02-live.png (Live) | nocturne-atlas | PASS — 72 expectation(s) held | `e5e2f342b7cf2239ba9d377281a3648731f473bef5357d0d0c4ffecd149f6ec6` |
| a03-dossier.png (Live > Flaky test triage) | nocturne-atlas | PASS — 72 expectation(s) held | `265cb536bc0980dd2b79f698250b89550b55b5b78662fe8bd3d47485cd07914d` |
| a03d-subagent.png (Dossier > builder) | nocturne-atlas | PASS — 72 expectation(s) held | `b22958d8017bc38e4c31b7974c7d8f651de53a7a381f5178c67f50a218e240ce` |
| a04-topology.png (Live > Topology) | nocturne-atlas | PASS — 72 expectation(s) held | `cfaa0be7f37bed61196ce552044e252ce820a1db5e58bc0a85668e31744d01fc` |
| a05-glyph-key.png (Live > Glyph key) | nocturne-atlas | PASS — 72 expectation(s) held | `a93faa9264e0281c868b4a6c53a37a99d86314729a4dd243e87f0ca7ca45b03f` |
| a06-capacity.png (Capacity) | nocturne-atlas | PASS — 72 expectation(s) held | `de298d23f085796d240426225f72d99a2e38ce9f5aabde7409fbd5665809a3fc` |
| a08-consumption-24h.png (Provider detail > Recorded consumption) | nocturne-atlas | PASS — 72 expectation(s) held | `b2b85f3f6527497365fe64d5c9c02642a697f4e699d1e337fbe057c744d43c32` |
| a08b-consumption-all.png (Consumption, all providers) | nocturne-atlas | PASS — 72 expectation(s) held | `964021938a41a974dbffc66bb5e295d33c2462bd8997c400d2bbe5523fdfae6e` |
| a08d-consumption-7d.png (Consumption > 7 days) | nocturne-atlas | PASS — 72 expectation(s) held | `f97bf7eb8e745223b343e89a4ac285a91fa1c57b3dbd5a5a3aefe5e96545b378` |
| a08e-consumption-30d.png (Consumption > 30 days) | nocturne-atlas | PASS — 72 expectation(s) held | `0851f81b36c324548476dd77b66b51fb60ae031d7775b271a43bd15cba3a29f9` |
| a09-schedule.png (Schedule) | nocturne-atlas | PASS — 72 expectation(s) held | `734bd64c49efdc7875eab9453ff9e5af0c5a5850d283a307b5f6f80152e79f03` |
| a11-editor.png (Task > Edit) | nocturne-atlas | PASS — 72 expectation(s) held | `7d365d9ec9b0258dc59fea55eb3b9649540c7afe051954ddaafda718d251f017` |
| a12-settings.png (Settings) | nocturne-atlas | PASS — 72 expectation(s) held | `1e60f3995e1fbfccd9ee3c130da74824ff95c7c04220632cc7e27a982df926b1` |
| a13-hosts.png (Hosts) | nocturne-atlas | PASS — 72 expectation(s) held | `25bd21148b3c9666e794fedaa6351b384eb9794050ebb3705811e50b88858c19` |
| a15-diagnostics.png (Settings > Diagnostics) | nocturne-atlas | PASS — 72 expectation(s) held | `dec3635f30b6431ba73c0ba551345cfc1ed1eb13fc2bf2a6121cead90c12b256` |
| a17-update.png (Settings > Updates > Install) | nocturne-atlas | PASS — 72 expectation(s) held | `6cdeeb90bfd5216baa42cd7bcf3f4b3ebb1f39bd2246710d3dd572834b72e3dd` |
| b01-needs-you.png (Home) | nocturne-home-plates | PASS — 19 expectation(s) held | `a035b6dad2f6889b9dce30fc9492f4bd6a55bf57e4b993fab7a223258e33cf9b` |
| b05-many.png (Live) | nocturne-atlas | PASS — 72 expectation(s) held | `1adb3658e5722416f3848e917a2179aaed1f6a6f56884f68c76048506ba4f20c` |
| b05c-many-home.png (Home) | nocturne-home-plates | PASS — 19 expectation(s) held | `f6719a5fc6f97c1d7b637214880c1b25b435118b33c02f4fc4d93ea9e653831c` |
| b10-parent-six.png (Live > Flaky test triage) | nocturne-atlas | PASS — 72 expectation(s) held | `c38a709063dd778b247e08ba7bf4205c3fbb2378b44b8b76ab14b4be36951fe1` |
| b10c-parent-six-topology.png (Live > Topology) | nocturne-atlas | PASS — 72 expectation(s) held | `1e1f72d7dc63db8ca84a2bd2df6113fa1feac93f98222fca0d66b913fd6247e9` |
| b11-schedule-running.png (Schedule) | nocturne-atlas | PASS — 72 expectation(s) held | `24793bed2a43406194c13e4c70bb32b38c80349d4fbc8b82c38deacf5094b2f8` |
| b16-provider-limited.png (Capacity > Gemini) | nocturne-atlas | PASS — 72 expectation(s) held | `0b068e6193aa4852c2211373c84ae2c89c09a943762d9cbca07930b789dc53d5` |
| b20-stale.png (Home) | nocturne-home-plates | PASS — 19 expectation(s) held | `1dff40dff39a8dce26c87e5e4d5a8a81983aa2bb13d8600abaa320ea0ee9b0dd` |
| b22-recovered.png (Home) | nocturne-home-plates | PASS — 19 expectation(s) held | `dce6040e70e3617b43c54f55feb888337348f234b4872d7e7b2b18d37d4c9c1c` |
| b23-other-host.png (Home on Remote) | nocturne-home-plates | PASS — 19 expectation(s) held | `9016627448bfe0d83f5bd7b4d1552a2f4bc0fe906cc1da93e4a0c62774184e87` |
| h03-history-open.png (Schedule > Execution history) | nocturne-history | PASS — 41 expectation(s) held | `dac3fd45a0909f33972209f45a487c72b0e80886197ed4e3292a92eca6dde6a8` |
| h06-history-skipped.png (Execution history > Skipped) | nocturne-history | PASS — 41 expectation(s) held | `728c314a2d0bf2d315b2cd133a7b96450da0d0ee177173f48fb30f50030b187f` |
| h09-series-runs.png (Schedule > a repeating task) | nocturne-history | PASS — 41 expectation(s) held | `00a25528a4274440d1f83dc2187a893017ad75e44b27a955eca453288c8d2818` |
| 04-connecting.png (Pairing > Connect) | x2-pair | PASS — 46 expectation(s) held | `c236705088f36d494e499c9cb574275e4171f7af29a0e083e0f2bbd4861c7b51` |
| 08-wrong-machine.png (Pairing) | x2-pair | PASS — 46 expectation(s) held | `0ae76fa2c2346151642e00c260673b0094c1fe788d1e8d847769a5f5cc1f1b9e` |
| 10-expired.png (Pairing) | x2-pair | PASS — 46 expectation(s) held | `44c5e0f83858f11a23c76f2b5e413c30fa72adc0b5a3d0d54e5b0acb343f179d` |
| 13-changed-key.png (Home) | x2-pair | PASS — 46 expectation(s) held | `ccc8181975964e62a2a7c34180fa14247f81521fe8ddad4146433695528c0645` |
| 01-add.png (Hosts > Add a machine) | x2-route | PASS — 79 expectation(s) held | `c5d691c296416f31cf1b944c789b1c18acf427e2d517fc1222b13ed330c7f716` |
| 02-verify.png (Add a machine > Verify) | x2-route | PASS — 79 expectation(s) held | `53cac5e4ef883f85ce2319046c642a07c995b24776ef11732520a983a66cbc65` |
| 05-jump-asks.png (Add a machine) | x2-route | PASS — 79 expectation(s) held | `38b0b8f27c2654f5a5c415a053902ee1a04a31fac546a0c00a32eeb2e67444d3` |
| 06-connected.png (Add a machine > Ready) | x2-route | PASS — 79 expectation(s) held | `1a31a3d6faa141b07be48acb59b8b375f5713626252f8792ff0978af5fa8f871` |
