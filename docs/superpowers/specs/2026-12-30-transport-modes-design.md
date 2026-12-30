# How you moved: better guesses, and a question when unsure

## Why
Traces called any ride with one rough location fix "metro", even where no metro exists; it never guessed
car, had no flights (anything over 250 km/h was thrown away) and never said how sure it was.

## Goals
- Guess walk, bike, car, bus/tram, metro, train and flight, each with a confidence.
- Rule out the impossible: no metro outside cities that have one.
- When unsure, ask with one tap. Never guess silently and never drop a trip.
- Your corrections always win, and similar trips learn from them.

Non-goals: a trained model, live tracking, push notifications.
Anti-goals: sending routes to anyone; asking about every short hop.

## Approaches
1. **Score the modes with rules, using lists stored with the app (chosen).** Explainable, private, no dependencies.
2. Train a model. Needs far more labelled trips than one person has.
3. Match every route to online maps. More precise, but tells a third party where you go.

## Design
- `brain/traces_modes.py` holds the scoring; `brain/geo/` holds airports, railway stations and metro cities.
- **Rough fixes** at the edges of a long silence tell when you really left and arrived, so a stop or
  flight gets its real times instead of being swallowed by "no data".
- **Flight**: hops too fast for the ground, or a long silent jump between two airports, at least 80 km
  apart in total. Airports at both ends make it certain; fast without airports is a question.
- **Ground vehicle**: each mode starts with a weight, multiplied by the evidence (speed, length, lost GPS,
  pressure steps, stations at both ends, your corrections of the same trip). Confidence is the winner's share.
- **Waiting for a bus**: standing 5 to 45 minutes at a bus stop, and even more at a bus station, favours bus
  over car, but still asks. A ride with a wait at a station in it becomes two. No wait says nothing, because
  the phone misses short ones, and your earlier answer for the same trip switches the hint off.
- **Rough fixes alone** no longer mean "vehicle" when you were walking or barely moving.
- **Asking**: below 60 % and at least 1 km, the trip is dashed with a "?" and a card offers the likeliest
  modes plus "Other" (the trip editor). An unexplained silence of 1 km or more gets the same card.
  The answer is stored as a normal correction in `my-trips.json`.
- A chip shows how many trips in the month need an answer and jumps to the next.

## Build order
Scoring and lists → flights → rough fixes at silences → confidence in `/month` and notes → viewer → deploy.
Each brain step is test-first (`python3 -m unittest discover tests`), and the whole history is compared
before and after, so days that were right stay right.
