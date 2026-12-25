# Privacy policy: Veil Utilities

This policy describes what the Veil Utilities Discord bot does with information about you. It covers the bot as published from the `aidendixon602-png/veil-utilities` repository. If you run your own copy of the bot, you are its operator and must publish your own policy.

**Operator:** aidendixon602-png (the repository owner).
**Contact for privacy requests:** GitHub issues at <https://github.com/aidendixon602-png/veil-utilities/issues>. For deleting your own data, use `.privacy delete` in Discord instead. You don't need to contact anyone to do that.

## What the bot reads and stores

Veil is a Discord bot. Discord gives it these things when it is in a server with you:

- your Discord user ID, username and display name, and the IDs of the servers and channels where you use it;
- the text of messages in servers where the bot runs, while it processes them for commands, automod, the message log and the snipe commands. Message text is not written to the database. The in-memory copies are described under [How long it's kept](#how-long-its-kept), and the message log can post copies to a log channel that the server chooses;
- the arguments you type to commands, and the attachments you send to commands such as OCR;
- reactions you add or remove, for the snipe commands, held in memory in the same way;
- roles and membership changes, which are needed for role, rank and access features.

The bot also stores, in its database, the records each feature needs. These are the main kinds, grouped by why they exist:

| Kind | Why it's stored | Erased by `.privacy delete`? |
|---|---|---|
| Custom command prefix | So your chosen prefix works everywhere | Yes |
| Last.fm and Roblox links | So `.lastfm` and `.roblox` know which account is yours | Yes |
| XP, level and message counts | Leveling and message leaderboards | Yes |
| Reminders | To send them when they're due | Yes |
| AFK status | To tell people you're away | Yes |
| Giveaway entries | To pick winners | Yes |
| Roles saved when you leave | To restore them if you rejoin, for 30 days | Yes |
| Warnings, moderation cases and staff notes about you | Server moderation records | Yes |
| Ticket and voice channel records you own | To find and control your channel | Yes |
| Bans, global bans, the blacklist and rank locks | Protecting servers from people who have caused harm | No, kept on purpose |
| Security incidents, staff audit entries, staff suspensions and role-change journals | Accountability and security review | No, kept on purpose |

Servers store their own settings, such as trusted-user lists. Those belong to the server, and its staff can change them. Erasing your data does not change a server's settings.

## What leaves the bot

Some features send data to outside services when you use them. Only the data each feature needs is sent.

| Service | When | What is sent |
|---|---|---|
| Discord | Always | Everything the bot does in Discord is governed by Discord's own terms and privacy policy. |
| An AI provider chosen by the operator (Groq, Google Gemini, OpenRouter, OpenAI, or a custom endpoint) | `.ask` questions and `.summarize` | Your question and recent conversation turns. `.summarize` sends the text of up to 50 recent channel messages with author display names. |
| Pollinations (free AI text and image service) | When the operator has no AI key, when the operator's provider fails, and for `.imagegen` | Your prompt. |
| OCR.space | `.ocr` | The image you send, for text recognition. |
| Google text-to-speech (through gTTS) | `.tts` | The text you give. |
| Google Translate | `.translate` | The text you give. |
| lrclib.net | Lyric searches | The song name you type. |
| Deezer (default) or Spotify (only when the operator sets Spotify credentials) | Music searches | The search text you type. |
| Music (Lavalink) nodes, public by default, or the operator's own | Playing music | Search text, track links, and the voice channel's audio stream. |
| Last.fm | `.lastfm` | The Last.fm username you linked. |
| Roblox | `.roblox` and the optional group features | Your Roblox user ID or username, and the group roles you ask about. |
| GitHub, PyPI, npm, CoinGecko, meme-api.com, nekos.best | The matching lookup commands | The name or term you type. |
| RSS and feed sources (Reddit, YouTube, Twitch, RSSHub) | Server feeds configured by staff | Public feed requests. |

We do not sell your data and do not give it to advertisers or data brokers. The bot doesn't send your data to train AI models. Each AI provider has its own terms, which may let it keep or use requests. Operators should choose providers whose terms match this policy.

## How long it's kept

- **Deleted messages, edits and reaction removals** (`.snipe` and related commands): held in memory, up to 50 per channel, and lost when the bot restarts. They are never written to the database.
- **AI conversation history**: held in memory, the last 12 messages per user and channel, and lost when the bot restarts.
- **Saved roles when you leave a server**: deleted after 30 days.
- **Reminders**: deleted once they have been sent or cancelled.
- **Everything else in the table above**: kept until you delete it with `.privacy delete`, a server's staff remove it, or the bot leaves the server. This version does not expire these records automatically.
- **Safety records**: kept until the operator removes them. This version does not expire them automatically.

Some services keep their own logs, under their own terms. Messages already posted in Discord channels, including moderation log messages a server sent to its own log channels, belong to that server and to Discord. The bot cannot delete them.

## How to delete your data

- `.privacy status` shows what the bot holds about you, by kind, and what it keeps on purpose.
- `.privacy delete` asks you to confirm, then erases your personal data in every server the bot shares with you. It cannot be undone. The bot replies with what it erased and what it kept.

When you delete your data, the bot removes your personal rows and clears the in-memory messages and AI history it holds about you. It keeps the safety records listed above, which protect the servers you share with the bot. Those records still show a Discord user ID.

If you can't use the command, or you want something other than erasure, open a GitHub issue using the contact above. Do not post personal information in public issues. Ask for a private route instead.

## Security

The bot keeps its Discord token, API keys and database credentials in its environment, not in the repository. Its logs redact tokens and secrets. Command and dashboard actions check permissions. The operator is responsible for protecting the database and its backups, including encryption at rest and access control on the hosting machine. This policy does not promise any particular hosting measure.

## Who may use the bot

Discord requires users to meet its minimum age. Veil is not for anyone younger than that age, or younger than the minimum age in their country.

## Changes

This policy changes when the bot's features change. The version in the repository is the current one, and the commit history shows earlier versions.
