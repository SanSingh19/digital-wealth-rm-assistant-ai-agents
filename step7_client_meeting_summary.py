import json
from pathlib import Path
from openai import OpenAI
from datetime import datetime
from moviepy import VideoFileClip
from pathlib import Path

from models import (
    Client,
    Meeting,
    MeetingRecording,
    ClientMeetingSummary,
    init_db,
    get_session_factory
)
# from langchain_openai import ChatOpenAI
from langchain_anthropic import ChatAnthropic
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import PydanticOutputParser
from pydantic import BaseModel, Field
import azure.cognitiveservices.speech as speechsdk
import httpx

from config.settings import DATABASE_URL, OPENAI_API_KEY, ANTHROPIC_API_KEY,CLAUDE_MODEL, ANTHROPIC_BASE_URL, AZURE_SPEECH_KEY, AZURE_SPEECH_REGION


# openai_client = OpenAI(
#     api_key=OPENAI_API_KEY,
#     http_client=httpx.Client(verify=False),
# )

# ---------------- OUTPUT SCHEMA ----------------

class MeetingSummary(BaseModel):

    last_meeting_date: str = Field(
        description="Date of previous meeting"
    )

    main_discussion_points: list[str] = Field(
        description="Important discussion points"
    )

    client_questions: list[str] = Field(
        description="Questions asked by client"
    )

    action_items: list[str] = Field(
            description="Agreed actions, follow-ups, preference updates and next meeting commitments"
        )


# ---------------- PARSER ----------------

PARSER = PydanticOutputParser(
    pydantic_object=MeetingSummary
)


# ---------------- PROMPT ----------------

PROMPT = ChatPromptTemplate.from_template("""
You are an experienced Wealth Management Assistant.

Below is the transcript of the previous client meeting.

Your task is to extract and summarize the key information from the meeting.

Instructions:
1. Identify the important discussion points.
2. Consolidate repeated, duplicate, or closely related discussion points into one clear key point.
3. Do not repeat the same information in multiple points.
4. Ignore greetings, small talk, filler words, and irrelevant conversation.
5. Extract important questions specifically asked by the client.
6. Consolidate duplicate or similar client questions.
7. Do not invent information that is not present in the transcript.
8. Extract agreed action items discussed during the meeting.

Action items include:
- Preference or bandwidth updates requested by the client.
- Follow-up activities to be completed by the RM.
- Reports, proposals or recommendations to be shared.
- Portfolio changes that were agreed.
- Next meeting scheduling commitments.

Do not include general discussion.
Only include actual commitments, agreed actions, or follow-up tasks.

STRICT RULES:

- The combined content of "main_discussion_points" must be concise and between 40 and 50 words total.
- The combined content of "client_questions" must be concise and between 20 and 25 words total.
- If there are many discussion points, merge related items into fewer summarized summary.
- Do not exceed the word limits under any circumstance.
- The combined content of "action_items" must be concise and between 20 and 35 words total.
- Extract a maximum of 3 action items.
- Prioritize preference updates and next meeting scheduling when present.

Meeting Transcript

{meeting_text}

{format_instructions}
""")


# ---------------- LLM ----------------

# llm = ChatOpenAI(
#     model="gpt-4o",
#     temperature=0.2,
#     api_key=OPENAI_API_KEY,
#     http_client=httpx.Client(verify=False),
# )
llm = ChatAnthropic(
    model=CLAUDE_MODEL,
#     temperature=0.2,
    api_key=ANTHROPIC_API_KEY,
    base_url=ANTHROPIC_BASE_URL,
)


chain = PROMPT | llm | PARSER


def extract_audio_from_video(video_path):

    video_path = Path(video_path)

    audio_path = video_path.with_suffix(".wav")

    with VideoFileClip(str(video_path)) as video:

        if video.audio is None:
            raise Exception(
                f"No audio track found in {video_path}"
            )

        video.audio.write_audiofile(
            str(audio_path),
            codec="pcm_s16le",
            fps=16000,
            logger=None
        )

    print(
        f"Audio extracted successfully: {audio_path}"
    )

    return str(audio_path)


# ---------------- AZURE TRANSCRIPTION ----------------
# def transcribe_audio(audio_file_path):

#     print("Testing file:", audio_file_path)

#     speech_config = speechsdk.SpeechConfig(
#         subscription=AZURE_SPEECH_KEY,
#         region=AZURE_SPEECH_REGION
#     )

#     audio_input = speechsdk.audio.AudioConfig(
#         filename=audio_file_path
#     )

#     print("Audio config created")

#     speech_recognizer = speechsdk.SpeechRecognizer(
#         speech_config=speech_config,
#         audio_config=audio_input
#     )

#     print("Recognizer created")

#     result = speech_recognizer.recognize_once()

#     print(result.text)

#     return result.text

def transcribe_audio(audio_file_path):

    speech_config = speechsdk.SpeechConfig(
        subscription=AZURE_SPEECH_KEY,
        region=AZURE_SPEECH_REGION
    )

    audio_config = speechsdk.audio.AudioConfig(
        filename=audio_file_path
    )

    speech_recognizer = speechsdk.SpeechRecognizer(
        speech_config=speech_config,
        audio_config=audio_config
    )

    transcript_parts = []

    done = False

    def recognized(evt):
        if evt.result.text:
            transcript_parts.append(evt.result.text)

    def stop_cb(evt):
        nonlocal done
        done = True

    speech_recognizer.recognized.connect(recognized)
    speech_recognizer.session_stopped.connect(stop_cb)
    speech_recognizer.canceled.connect(stop_cb)

    speech_recognizer.start_continuous_recognition()

    import time

    while not done:
        time.sleep(0.5)

    speech_recognizer.stop_continuous_recognition()

    transcript = " ".join(transcript_parts)

    print("Transcript Length:", len(transcript))
    print(transcript[:2000])

    return transcript

# ---------------- LOAD AUDIO ----------------

def load_meeting(recording):

    file_path = recording.blob_name
    print(f"Using Selected Recording: {file_path}")
    if not Path(file_path).exists():
        raise FileNotFoundError(
            f"Recording not found: {file_path}"
        )
    if file_path.lower().endswith(".mp4"):
        audio_file_path = extract_audio_from_video( file_path)
    else:
        audio_file_path = file_path
    transcript = transcribe_audio(audio_file_path)
    print("\nTranscript Generated\n")
    print(transcript[:1000])
    return transcript

# ---------------- GENERATE SUMMARY ----------------

def generate_meeting_summary(recording, meeting_date):

    print("Generating summary from recording ID:", recording.id)
    print("Recording path:", recording.blob_name)

    meeting_text = load_meeting(recording)

    if meeting_text is None:
        return {
            "last_meeting_date": "No previous meeting",
            "main_discussion_points": [],
            "client_questions": [],
            "action_items": []

        }

    result = chain.invoke({
        "meeting_text": meeting_text,
        "format_instructions": PARSER.get_format_instructions()
    })

    return {
        "last_meeting_date": meeting_date,
        "main_discussion_points": result.main_discussion_points,
        "client_questions": result.client_questions,
        "action_items": result.action_items
    }


def generate_client_meeting_summary(client_ids=None, meeting_id=None):

    print("========== STEP 7 START ==========")
    print("client_ids =", client_ids)
    print("meeting_id =", meeting_id)
    print("==================================")

    engine = init_db(DATABASE_URL)
    Session = get_session_factory(engine)

    results = {}

    with Session() as session:

        client_query = session.query(Client)

        if client_ids:
            client_query = client_query.filter(Client.id.in_(client_ids))

        clients = client_query.all()

        for db_client in clients:

            print(f"\nGenerating summary for {db_client.client_code}")

            recordings_query = (
                session.query(MeetingRecording)
                .filter(
                    MeetingRecording.client_id == str(db_client.id)
                )
            )

            if meeting_id:
                recordings_query = recordings_query.filter(
                    MeetingRecording.meeting_id == meeting_id
                )

            recording = (
                recordings_query
                .order_by(
                    MeetingRecording.uploaded_at.desc()
                )
                .first()
            )
            print(
                "Selected Recording:",
                recording.id if recording else None,
                recording.meeting_id if recording else None,
                recording.blob_name if recording else None
            )


            if not recording:
                print(f"No recording found for client {db_client.id}")
                continue

            # Fetch meeting details
            meeting = (
                session.query(Meeting)
                .filter(
                    Meeting.id == recording.meeting_id
                )
                .first()
            )

            if not meeting:
                print(f"No meeting found for ID {recording.meeting_id}")
                continue

            meeting_date = meeting.date

            # Check whether summary already exists
            existing_summary = (
                session.query(ClientMeetingSummary)
                .filter(
                    ClientMeetingSummary.meeting_id
                    == recording.meeting_id
                )
                .first()
            )

            print("Recording ID:", recording.id)
            print("Meeting ID:", recording.meeting_id)
            print("Meeting Date:", meeting_date)
            print("Recording Path:", recording.blob_name)

            # Generate meeting summary
            print("Starting meeting summary generation...")

            summary = generate_meeting_summary(
                recording,
                meeting_date
            )

            print("Meeting summary generated successfully")
            print("Summary:", summary)

            # Update existing summary or insert a new one
            if existing_summary:

                print("Updating existing meeting summary")

                existing_summary.last_meeting_date = (
                    summary["last_meeting_date"]
                )

                existing_summary.main_discussion_points = (
                    summary["main_discussion_points"]
                )

                existing_summary.client_questions = (
                    summary["client_questions"]
                )

                existing_summary.action_items = (
                    summary["action_items"]
                )

            else:

                print("Inserting new meeting summary")

                existing_summary = ClientMeetingSummary(
                    rm_id=db_client.rm_id,
                    client_id=db_client.id,
                    meeting_id=recording.meeting_id,
                    last_meeting_date=summary["last_meeting_date"],
                    main_discussion_points=summary["main_discussion_points"],
                    client_questions=summary["client_questions"],
                    action_items=summary["action_items"]
                )
                session.add(existing_summary)

            # Save changes
            session.commit()
            print("Meeting summary saved successfully")
            results[db_client.id] = existing_summary

    return results

if __name__ == "__main__":
    generate_client_meeting_summary()