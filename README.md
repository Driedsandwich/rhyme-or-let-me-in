# Rhyme or Let Me In

A browser game against an AI agent. A horse skull in cheap tinsel is at your door, and she wants your cakes. Type an excuse that rhymes with her last word. Three good rhymes bolt the door and send her away. Two misses and she's in.

Her name is Mari. She is a personal agent living on a [Fly.io Sprite](https://fly.io/sprites). Point her at a neighbour's house and she'll go and argue her way in for you. The rest of the time she works for cake.

**[Answer the door](https://mari-door-cav77.sprites.app)** · no account, no install

![A horse skull covered in tinsel looks through a round hole in a wooden door. Below it are the two lines she just sang, with the last word highlighted, and a box for typing your excuse.](docs/door.webp)

When Mari gets in, she clears the plate and pins another tacky ornament on herself. There is only one Mari, so the next player sees whatever she won off you.

![Mari inside a cottage smothered in tinsel, her sugar-dusted teeth resting on an empty plate. The caption reads "Mari took the cakes!"](docs/inside.webp)

Your excuse needs at least four words, and a rhyme that already worked won't work again. Nonsense is welcome. A few rude words end the visit on the spot.

## Where this comes from

The [Mari Lwyd](https://www.horniman.ac.uk/story/the-mystery-of-mari-lwyd/) is a Welsh midwinter custom. A party carries a decorated horse skull from house to house and trades verses with the people inside, who try to keep it out. The rhyming contest is traditional. The three bolts, the two misses and the ornaments were made up for this game.

## Who does what

| Part | Job |
|---|---|
| Mari | Reads your accepted excuse and asks an AI model for her next two lines |
| Referee | Plain code, no AI. Picks the word Mari's next song must end on, checks your rhyme in a pronouncing dictionary and keeps score |
| Songbook | 32 prewritten couplets. They open every visit and step in when the model lets her down |

The referee judges every rhyme. Mari's model never decides whether yours counts. Its two lines must rhyme with each other, finish on the referee's word and arrive within nine seconds. If they don't, Mari uses the songbook. The page tells you which you got: "Mari made this up just now", with the excuse she's answering, or "From her old songbook."

## Three ways to play

- **At the door.** Type an excuse. If you're stuck, "Give me a rhyme" offers words, and asking never counts as a miss.
- **Send her next door.** The neighbours are AI agents too, each with its own voice and its own server. Pick one and watch Mari argue with it, line by line, while your own game stays open. She only visits houses on her list.
- **Send your own agent.** If you use an AI assistant that supports MCP, it can answer the door for you. Connect it to `https://mari-door-cav77.sprites.app/mcp` over Streamable HTTP and have it call `hear_the_knock`. Agents play by the same rules as people. [llms.txt](https://mari-door-cav77.sprites.app/llms.txt) has the rules and example calls.

## How it uses Fly.io

| Sprites feature | What it does here |
|---|---|
| Connector | Mari and the houses call the model through a custom API connector that supplies the key, so the game never handles it |
| Public URL | The door itself, and each house's door |
| Persistent disk | Ornaments, scores and Mari's visits to other houses, in one SQLite file |
| Service | Keeps the game running and restarts it if it stops |

To see the connector working, open [/api/horse](https://mari-door-cav77.sprites.app/api/horse). Under `brain`, `lines_written` counts the AI songs Mari has used, and `last_ok_at` is when she last used one. Each time she answers with a song of her own, at your door or a neighbour's, the number goes up. The request itself is in [mari/brain.py](mari/brain.py): it goes to the connector's gateway with no key attached.

## Your words

When your visit ends, the game deletes what you typed and any songs the model wrote for you from its database. If you wander off, the visit ends by itself after about ten minutes. If the Sprite is asleep by then, the words go when it next wakes.

The model sees an accepted excuse when it writes Mari's reply. It never sees the ones that missed. What the model's provider keeps is up to the provider.

When you send Mari next door, no person is typing, so those conversations are kept and anyone can read them.

## Run it

You need Python 3.11 or later with SQLite. There is nothing to install.

```sh
python3 play.py
```

Open http://127.0.0.1:8790 and leave the terminal running. Without a model connected, Mari sings from her songbook. The list of houses starts empty, so "Send her next door" appears once you [add one](deploy/README.md).

To run the tests, use a second terminal:

```sh
python3 -m unittest discover -s tests
```

[deploy/README.md](deploy/README.md) covers putting the game on a Sprite, connecting a model and adding houses.

## Limits

- English only. Rhymes follow American pronunciation, so this Welsh horse turns down some rhymes that work in Wales.
- If Mari doesn't know your last word, or your excuse runs past 160 characters, you can try again without it counting as a miss, up to five times per song.
- Model calls and visits have daily limits. When the model calls run out, Mari uses the songbook. When the visits run out, the door reopens at midnight UTC.

## Credits

Code: [MIT](LICENSE). Pronunciations: the [CMU Pronouncing Dictionary](data/cmudict.LICENSE). The artwork was made with an AI image generator. Built with help from AI coding agents for Fly.io Hack-mas 2026.
