# Basar

Basar makes on-brand social images. A person describes an image, and Basar applies the brand's identity and the target platform's size.

## Language

**User**:
A person with a Basar account, who owns one or more **Brands**.
_Avoid_: Customer, member

**Agent**:
An AI assistant, such as Claude or Codex, that a **User** connects to Basar to act on their behalf. It reaches every **Brand** that **User** owns.
_Avoid_: Bot, client, integration

**Agent access**:
Whether a **User**'s **Agents** may use Basar. Each **User** turns it on or off for all their **Agents** at once.
_Avoid_: Connection, permission

**Brand**:
A business identity owned by one **User**, with its own **Brand Kit**, **Provider Keys** and **Generations**.
_Avoid_: Workspace, project, client

**Brand Kit**:
The answers that describe a **Brand**'s identity: tagline, tone, audience, colors and words to avoid.
_Avoid_: Guidelines, questionnaire, profile

**Provider**:
An outside AI service that makes images, such as OpenAI or Gemini.
_Avoid_: Model, vendor

**Provider Key**:
A **User**'s own credential for a **Provider**, stored on a **Brand**. The **Provider** bills the **User** for what it is used for.
_Avoid_: API key, token

**Generation**:
One request to make one image for a **Brand**, together with its outcome, whether it succeeds or fails.
_Avoid_: Image, job, render
