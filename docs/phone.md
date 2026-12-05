# Fealty on your phone

Fealty keeps running on your PC. Your phone (iPhone or Android) opens it through **Tailscale**, a
free app that links your own devices in a private network. Nothing is opened on your router or to the
internet, and it costs nothing (Tailscale's Personal plan is free for personal use).

The PC must be **on, awake and with Fealty open** while you use it from the phone.

## 1. Set a PIN (on the PC)

Open Fealty on the PC → **Settings** → **Phone access** → type a PIN (at least 6 characters) twice →
**Set PIN**. Any other device will have to enter it once; the PC itself never asks for it.

## 2. Install Tailscale on both devices

1. **PC:** download it from <https://tailscale.com/download/windows>, install it and sign in.
2. **Phone:** install **Tailscale** from the App Store (or Google Play) and sign in with **the same
   account**. Turn it on (it shows as a VPN).

Both devices now appear in your Tailscale admin console (<https://login.tailscale.com/admin/machines>).

> **Before the next step:** the PC's Tailscale name becomes part of a web address that is recorded in
> public certificate logs. If it contains your real name (for example `marias-laptop`), rename the
> machine in the admin console first (… → *Edit machine name*), for example to `home-pc`.

## 3. Share Fealty inside your network (on the PC)

Open PowerShell and run:

```powershell
tailscale serve --bg 8000
```

(Use the port Fealty runs on; 8000 unless you changed it.) The first time, Tailscale may ask you to
turn on **HTTPS certificates**: follow the link it prints and accept. When it's done it prints an
address like `https://home-pc.tail1234.ts.net`. `--bg` keeps it working after restarts.

> **Never run `tailscale funnel`.** Funnel puts the address on the public internet. `serve` keeps it
> inside your own private network.

## 4. Open it on the phone

With Tailscale on, open that address in Safari (or Chrome), enter your PIN, and you're in. The phone
stays signed in for 90 days.

**As an app:** in Safari tap **Share** → **Add to Home Screen**. Fealty then opens from its own icon,
without the browser bars.

## Keep the PC awake

If the PC sleeps, the phone can't reach Fealty. In Windows: **Settings → System → Power** → set
"When plugged in, put my device to sleep after" to **Never** (the screen can still turn off).

## Stop or undo

- **Sign a phone out:** on the PC, Settings → Phone access → *Sign out all devices*.
- **Turn phone access off:** Settings → Phone access → *Turn phone access off* (deletes the PIN).
- **Stop sharing:** in PowerShell on the PC, `tailscale serve reset`.

## Safety notes

- Only devices signed in to your Tailscale account can reach the address, and they still need the PIN.
- 5 wrong PINs lock phone sign-in for 15 minutes.
- The Setup page, updates, the Google connection and the PIN itself can only be changed on the PC.
