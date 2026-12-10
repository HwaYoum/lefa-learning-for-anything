from typing import Literal

from pydantic import BaseModel, Field, field_validator


class LearningIntent(BaseModel):
    action: Literal["create", "revise"]
    course_id: str | None = Field(default=None, max_length=64)
    question: str = Field(default="", max_length=400)
    study_minutes: int | None = Field(default=None, ge=1, le=720)
    recommend_dates: bool = False
    publish_calendar: bool = False
    start_date: str | None = Field(default=None, pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    start_time: str | None = Field(default=None, pattern=r"^[0-9]{2}:[0-9]{2}$")

    @field_validator("course_id", "start_date", "start_time", mode="before")
    @classmethod
    def blank_is_unspecified(cls, value):
        return (value.strip() or None) if isinstance(value, str) else value


class Goal(BaseModel):
    title: str = Field(min_length=1, max_length=180)
    level: str = Field(min_length=1, max_length=100)
    days: int = Field(ge=1, le=365)
    lesson_count: int | None = Field(default=None, ge=1, le=60)
    topics: list[str] = Field(min_length=1, max_length=10)
    search_query: str = Field(min_length=1, max_length=200)


class RankedTitles(BaseModel):
    video_ids: list[str] = Field(max_length=12)


class Coverage(BaseModel):
    missing_topics: list[str] = Field(max_length=10)
    next_query: str = Field(max_length=200)
    reason: str = Field(min_length=1, max_length=500)


class PlannedLesson(BaseModel):
    title: str = Field(min_length=1, max_length=180)
    objective: str = Field(min_length=1, max_length=500)
    segment_ids: list[str] = Field(min_length=1, max_length=8)


class Curriculum(BaseModel):
    lessons: list[PlannedLesson] = Field(min_length=1, max_length=60)


class OutlineLesson(BaseModel):
    title: str = Field(min_length=1, max_length=180)
    objective: str = Field(min_length=1, max_length=500)
    summary: str = Field(min_length=1, max_length=300)
    estimated_minutes: int = Field(ge=1, le=720)


class Outline(BaseModel):
    lessons: list[OutlineLesson] = Field(min_length=1, max_length=60)


class LessonSources(BaseModel):
    lesson_id: str
    segment_ids: list[str] = Field(max_length=8)


class CurriculumSources(BaseModel):
    lessons: list[LessonSources] = Field(min_length=1, max_length=60)


class SearchVideos(BaseModel):
    query: str = Field(min_length=1, max_length=200)


class AnalyzeVideo(BaseModel):
    video_id: str = Field(min_length=1, max_length=40)


class FinishResearch(BaseModel):
    reason: str = Field(min_length=1, max_length=400)


class MissingEvidence(FinishResearch):
    missing_topics: list[str] = Field(min_length=1, max_length=60)


class RevisionTarget(BaseModel):
    lesson_id: str
    title: str = Field(min_length=1, max_length=180)
    objective: str = Field(min_length=1, max_length=500)


class RevisionOutline(FinishResearch):
    lessons: list[RevisionTarget] = Field(max_length=60)
    requires_research: bool


class LessonContent(BaseModel):
    lesson_id: str
    notes: list[str] = Field(min_length=1, max_length=8)
    practice: str = Field(min_length=1, max_length=1000)
    recap_question: str = Field(min_length=1, max_length=500)
    reading_minutes: int = Field(ge=1, le=720)
    practice_minutes: int = Field(ge=1, le=720)
    next_step: str = Field(default="", max_length=500)


class Content(BaseModel):
    lessons: list[LessonContent] = Field(min_length=1, max_length=60)


class CourseOutline(Outline):
    goal: Goal


class CourseLesson(LessonContent):
    segment_ids: list[str] = Field(max_length=8)


class CourseDraft(BaseModel):
    lessons: list[CourseLesson] = Field(min_length=1, max_length=60)


class ClarificationQuestion(BaseModel):
    question: str = Field(min_length=1, max_length=400)


class RevisedLesson(PlannedLesson, LessonContent):
    pass


class Revision(BaseModel):
    reason: str = Field(min_length=1, max_length=500)
    replacements: list[RevisedLesson] = Field(max_length=60)


class SegmentEvidence(BaseModel):
    concept: str = Field(min_length=1, max_length=140)
    summary: str = Field(min_length=10, max_length=900)
    observed_evidence: str = Field(min_length=5, max_length=500)
    keywords: list[str] = Field(max_length=8)
    evidence_type: Literal["spoken", "visual", "both"]
    confidence: Literal["high", "medium", "low"]


class RawSegment(SegmentEvidence):
    start: int = Field(ge=0)
    end: int = Field(ge=1)


class ClipEvidence(SegmentEvidence):
    clip: int = Field(ge=1)


class ClipAnalysis(BaseModel):
    reason: str = Field(min_length=1, max_length=500)
    matches: list[ClipEvidence] = Field(max_length=8)


class VideoAnalysis(BaseModel):
    suitable: bool
    reason: str = Field(min_length=1, max_length=500)
    segments: list[RawSegment] = Field(max_length=100)
