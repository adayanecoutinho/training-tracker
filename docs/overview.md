---
description: "Site page: what the project is, the problem it solves, how it works in four points and its status."
---

# training-tracker

Strength workouts, cardio and old training logs in one database, with the same numbers for a dashboard and an AI chat.

## The problem

Strength workouts live in one app, cardio in another and older sessions in handwritten logs. The same exercise has several names, and the same workout can appear twice. Ask an AI chat about progress and it may add up the wrong rows.

<picture>
  <source media="(max-width: 640px)" srcset="assets/tt-overview-vertical.svg">
  <img src="assets/tt-overview.svg" width="720" alt="Workouts from the Hevy strength app, cardio from Strava and old handwritten logs go into training-tracker, which is safe to re-run, gives each exercise one name and recounts the weekly volume, then one database gives the same numbers to a private dashboard and to an AI chat, which can write only a routine in Hevy and its own notes, and only after I say yes.">
</picture>

**1,204** tests passed in CI · **3** sources in one database · **2** narrow write paths

The [tests](quality.md#tests) use fictional data and a fake Hevy. They show that the rules hold, not how good a chat's answer is: for that, see [the result of one live run](quality.md#evaluation-of-chat-answers).

## The solution

A small Python package loads the three sources into Postgres. A private dashboard and an AI chat then read the same SQL views.

- **Safe to run again.** Running a sync a second time adds nothing twice.
- **One definition per metric.** Every training metric that the chat and the dashboard share is defined once, in a SQL view. A separate recount checks the weekly volume.
- **Numbers with their source.** The chat reads views and notes, never tables. Each metric it gets comes with its view, its unit and the date of the latest data.
- **Two writes only.** The chat can write a routine in Hevy and its own notes, and only after the owner's yes.

> The yes is required by the instructions given to the chat. The server checks that the routine is the one previewed, but it cannot prove that the yes was given.

## Privacy

The data is about one person's training. The examples on this site and in the repository use fictional data only. The live evaluation reads the real data, and only its result is published. When a chat calls a tool, the answer reaches that chat's model provider.

## Status

The MCP server has been in personal use since December 2026. One user. The chat reaches it through [mcp-gateway](https://github.com/adayanecoutinho/mcp-gateway), which has the login and the access rules.

## Go deeper

[Demo](demo.md) · [Architecture](../ARCHITECTURE.md) · [Decisions](decisions.md) · [Quality](quality.md) · [Code](https://github.com/adayanecoutinho/training-tracker)

## My role

I defined the problem, the safety rules and the acceptance criteria, made and recorded the architecture decisions, and own the system in production. AI coding agents wrote code under my direction and review.
