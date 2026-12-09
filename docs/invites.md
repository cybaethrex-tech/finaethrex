# Inviting someone to the demo: the owner's steps

Use this when the person is not at your screen. They set up their own password and
authenticator on the site, and their account works only once you approve it. (If they
are with you, `add` is quicker: see `deploy-demo.md`, section 5.)

Every command runs on the server, over SSH. Set this once per SSH session:

```bash
A="sudo -u finaethrex /opt/finaethrex/app/.venv/bin/finaethrex-accounts --file /opt/finaethrex/accounts/accounts.json"
```

Before the first invite, the server needs the setup in `deploy-demo.md`, section 5,
"Before the first invite". Do it once.

## 1. Invite

```bash
$A invite --user dora --db /opt/finaethrex/data/finaethrex.db
```

- The username is lowercase letters, digits, `.`, `_` or `-`.
- It prints a **temporary password**, such as `k7m2p-9qrst-vwxyz-abcde`. **It is shown
  only this once.** Nothing keeps it but you.
- It works **once**, and only for **48 hours**. The time it stops working is printed.
- Nothing about this person's phone exists yet. There is no key to send.

## 2. Send the person three things

1. The site's address: `https://<host>/login`.
2. Their username: `dora`.
3. The temporary password.

Send the temporary password by a different route from the other two. For example, put
the address and username in an email and the temporary password in a text message.
Then someone who reads one message still cannot sign in.

Tell them:

> Open the address and sign in with your username and the temporary password. **Leave
> the 6-digit code box empty.** You will then have 15 minutes to choose your own
> password and add the account to Google Authenticator (install it first). When the
> page says your account is awaiting approval, you are done: I'll tell you when it
> works.

## 3. What they do

1. They sign in with the username and temporary password, with the code box empty.
   The temporary password stops working at that moment.
2. The setup page opens. It shows nothing from the dashboard. Within 15 minutes they:
   - choose their own password, typed twice. It must be at least 12 characters, not
     the temporary password, and not their username (nor contain it, for names of four or
     more characters);
   - in Google Authenticator, tap **+** then **Scan a QR code** and scan the page's QR
     code. Or they can tap **Enter a setup key** and type the key the page shows as
     text;
   - type the 6-digit code the app shows, then **Finish setup**.
3. The page then says *"Your account is set up"*, then *"It is now awaiting approval.
   You cannot sign in yet: the owner has to approve the account first, and will let you
   know when it is ready."*

If they press **Leave without saving**, or do not finish within 15 minutes, nothing is
saved. Their temporary password is already used up, so invite them again (step 6). If
they only closed the tab, they can open the address again in the same browser within
the 15 minutes and carry on.

## 4. See that it is waiting

```bash
$A list
```

| `list` line starts with | Meaning | What to do |
|---|---|---|
| `pending: invite expires <time>` | Sent, not used yet | Wait |
| `pending: invite expired <time>` | Not used within 48 hours | Invite again, or delete |
| `pending: invite used, setup not finished` | Signed in, but did not finish setup | Invite again, or delete |
| `awaiting approval: set up <time>` | Finished setup, waiting for you | Step 5 |
| `enabled` / `disabled` | An ordinary account | Nothing |

The database's sign-in record shows each step. The command is in `deploy-demo.md`,
section 5. The rows are `invited`, `setup_started`, then `setup_completed`. A wrong code
on the setup page shows as `setup_refused`. So does a setup that could not be saved
because the invite was cancelled or replaced meanwhile.

## 5. Approve it

Check the setup time matches when you expect they did it. Then:

```bash
$A enable --user dora
```

It shows when setup was finished and asks you to type `dora`. Until you do, nothing
changes. If anything about the account changed since `enable` read it (another
command, or a new invite), it refuses: run `list` and look again.

Tell the person they can now sign in with their username, their own password and a
code from the app. From then on it is an ordinary account: `disable`, `enable` and
`delete` work as usual.

## 6. Cancel, or start again

- **Cancel**, whether it is pending or awaiting approval:

  ```bash
  $A delete --user dora    # type dora to confirm
  ```

  The temporary password stops working at once. A setup page open in their browser
  ends at their next click, and nothing they type there is saved.

- **Start again** (expired, used up, or they lost the temporary password): run the step
  1 command again. It asks you to type the name, and the old temporary password and any
  setup waiting for approval stop working. Send the new temporary password.

## If something goes wrong

- **"Wrong username, password or code"**: the temporary password is wrong, expired, or
  already used. The site does not say which. Check `list`. If `list` shows the invite
  still open, the service may not be able to write the accounts file: see the last item.
- **Five wrong tries** lock that username for 15 minutes, and the address they
  are signing in from for 5. Other accounts are not affected.
- **They lost their phone after approval**: run `$A add --user dora` with them at your
  screen, or `delete` and invite them again.
- **The journal says `the service cannot write …`**: the server setup in
  `deploy-demo.md`, section 5, "Before the first invite", is missing or was undone.
  Until it is fixed, invited people cannot sign in with their temporary password.
