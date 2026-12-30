# Desktop companion and voice

The companion is a small hologram that stays above your windows. It shows what APEX-QUANTUM is doing, warns you, and
answers questions, also while no page is open. It is a program of its own: closing the browser or the application does
not end it, and it connects again by itself.

**It cannot trade.** It knows eight routes of the application, and none of them places, confirms, or cancels an order,
changes a limit, or turns a stop on or off. Its key could not do any of that either. A test reads the list of routes in
the code and another tries the forbidden ones with the companion's own key.

## Start it

1. Start APEX-QUANTUM as usual with `start.bat`.
2. Double-click `companion.bat`. The first time it installs the part that draws on the desktop: 82 MB to download, about
   250 MB on the disk, in a folder of its own (`.apex-quantum\venv-companion` in your user folder).
3. Press **Connect** in the companion. A page opens. If it shows the same code, press **Allow this companion**.

On macOS and Linux: `python3 start.py --companion`. There it shows states and answers typed questions. Speaking and
reading aloud need Windows.

A click opens the panel, and Esc makes it small again. Drag the hologram to where you want it. A right-click shows the
menu: quiet mode, reading aloud, always on top, start with Windows, your own pictures, disconnect, and close. A second
start shows the companion that is already there, and `python -m apps.companion --stop` ends it.

## What it shows

| State | How it looks | When |
|---|---|---|
| Calm | Slow orb, 8 pictures a second | Nothing needs you |
| Listening | Golden rings that spread | Windows voice typing writes into the question field |
| Thinking | Turning dashes | A question is being answered |
| Speaking | Rays that jump with each spoken word | An answer is read aloud |
| Working | A ring that fills | An AI council session is running: the step, who is working, and how far it is |
| Alert | Red or amber pulse with a mark | An unread warning. The panel says how serious it is and what to do |
| Quiet | A moon, no movement | You asked for calm. Only serious alerts are shown |
| Not running, not connected | Grey, no movement | The application is off, or the companion has no key |

What you are doing comes first, then a serious alert, then work, then a lesser warning. The rules are in
`apps/companion/moods.py` and are tested without a screen. New notifications also appear as a message of Windows.

Four identities can be asked. JARVIS answers through the application's own agents. ULTRON, OPTIMUS PRIME, and BUMBLEBEE
answer through a session of the AI council with that one member, so each sentence is checked like on the council page. A
member without a key says so.

### The pictures

The orb, the four marks, and the faces are vector drawings made for this application (`apps/companion/art.py`): an orb,
a gauge with a visor, two camera lenses, and a scout with feelers. They are not the figures from any film or toy, whose
artwork belongs to other companies and may not be given away with this software. To use pictures that you have the right
to use, put `jarvis.png`, `ultron.png`, `optimus.png`, and `bumblebee.png` in a folder and choose it in the menu. A
missing or damaged picture falls back to the built-in face.

## How it connects, and what protects it

- **Pairing.** The companion asks the application on the same computer for a connection and shows a code of eight
  characters. You compare it on a page where you are signed in, and allow it. The companion then fetches its key once,
  with a secret that only it has. A request ends after ten minutes, and at most five can wait.
- **Who can ask.** Only a program on the same computer. The route refuses another address, and it refuses everything
  that a web page sends, which is recognized by the `Origin` and `Sec-Fetch-Site` headers of every browser.
- **The key** can read and ask (`read`, `analyze`), ends after a year, and can be revoked on the page *Desktop companion*
  or in the settings. Connecting the same computer again revokes the earlier key.
- **Where the key is kept.** Windows encrypts it for your Windows account (DPAPI). On other systems the file can be read
  by you only.
- **On the way.** Without encryption the companion talks to this computer only. Another computer needs an `https`
  address (`--address`). It follows no redirect and uses no proxy, so the key goes nowhere else.
- **Answers are plain text.** A link or picture in an answer, a headline, or a notification stays text, so nothing from
  outside can load something or be clicked.
- **Nothing is kept.** Questions and answers are not written to the disk by the companion. Its settings file holds the
  position, the chosen identity, and the switches of the menu.

## Voice

### On the pages

Hold the microphone button at the top of any page, or the V key, and speak. Let go to send. Settings, *Voice* sets the
language, the voice, its speed, and where speech becomes text.

- The browser turns speech into text. Chrome sends the sound to Google, Edge to Microsoft, and Safari to Apple. The page
  says which one before the first recording, and asks. A browser that can do it on the computer is offered as a choice.
- The application gets only the text. It has no route that accepts sound, and it keeps no recording.
- While it listens, the button and the orb show it. The browser decides when a sentence has ended and then stops by itself;
  the button shows that it has stopped. Speaking again interrupts an answer that is being read.
- A wake word is off, and can be turned on only where speech stays on the computer.
- "Buy 10 Reliance at 1500" fills in the order form and stops there. You read it and press the button yourself, and a
  real order still needs its own confirmation. Voice alone never authorizes anything.

### In the companion

The microphone button opens the voice typing of Windows (Windows key and H) in the question field. Windows shows its own
sign while it listens and sends the sound to Microsoft, if *Online speech recognition* is on in the settings of Windows
under Privacy & security, Speech. The companion never opens the microphone. It explains this the first time and starts
only at the second press. A pause of two seconds sends the question. What Windows writes after that is not sent.

Answers are read by the voices that are installed in Windows, on this computer. English of India is taken first, if it is
installed. Press the button to interrupt.

## What it costs

Measured with `python -m apps.companion --measure 20`, which prints the figures and ends:

| Computer | State | Processor, of one core | Memory |
|---|---|---|---|
| Linux, 4 cores, no screen (30 December 2026) | Calm, small | 1.4 % | 91 MB |
| The same | Application not running | 0.06 % | 91 MB |

GitHub measures it on Windows Server at every push, in the step *Show the desktop companion and measure it*. A graphics
card is not needed: everything is drawn by the processor. The companion runs below normal priority, asks the application
every 5 seconds, every 20 in quiet mode, and ever more rarely when nobody answers.

## Why Qt, and not Tauri or Electron

Checked on 30 December 2026. Tauri 2.13 and Electron 45.6 were the current versions.

| | Tauri | Electron | Qt for Python (chosen) |
|---|---|---|---|
| Windows | Uses WebView2, a part of Windows 11 | Brings its own Chromium | Draws natively. No web page inside |
| Transparent window above others, icon near the clock | Yes | Yes | Yes |
| Security | Small Rust core. A web view shows the content | Chromium and Node.js must be updated by us, often | No web view, so no page can run a script in it |
| Size | Small installer, about 1 MB in one published measurement | About 106 MB in the same measurement | 82 MB download, installed by the start file |
| Memory, idle | 142 MB in the same measurement | 149 MB | 91 MB, measured here |
| Needed to build and test | Rust, Node.js, and a code signature | Node.js and a code signature | Nothing new. Python is already there |
| Tests without a screen | Needs a driver and a window | The same | Runs in the normal test suite, also on Windows |

The deciding points: an unsigned program of our own would be stopped or warned about by Windows (SmartScreen, Smart App
Control), and signing costs money and needs a verified identity. Python and its packages are installed by the start file
already. One language also means one set of checks. The published figures for Tauri and Electron come from
[tech-insider.org](https://tech-insider.org/tauri-vs-electron-2026) and were not measured here, so they are only a rough
guide. If the companion is ever sold as a signed product, Tauri would be the next choice.

## What was tested, and what was not

Tested automatically: every rule for the states, all drawings, the panel, dragging, quiet mode, pairing against the real
application, what the key cannot do, a stopped and restarted application, a second start, own pictures, and the settings
file. On GitHub's Windows also: `companion.bat`, the encrypted key, start with Windows, reading aloud with a Windows
voice (into silence), and the figures above.

Not tested: a real microphone and Windows voice typing with a person, how the voice sounds, several screens with
different scaling, a home PC, and macOS.
