#!/usr/bin/env python3
"""
lyrics_notes_rhythm_creator.py — Lyrics, Notes, and Rhythm Creator Subagent for KokertechAI.

Specialized sub-agent for creating song lyrics, musical notes, and rhythmic patterns.
Extends the base SubAgent class with music-specific capabilities.
"""

from typing import List
from sub_agents import SubAgent
from logging_config import get_logger

logger = get_logger(name="LyricsNotesRhythmCreator")


class LyricsNotesRhythmCreator(SubAgent):
    """
    Lyrics, Notes, and Rhythm Creator — generates song lyrics, musical notation,
    and rhythmic patterns for musical composition.
    
    This sub-agent specializes in:
    - Writing song lyrics in various styles and genres
    - Creating musical notes and melodies
    - Designing rhythmic patterns and time signatures
    - Combining lyrics with musical elements
    """

    def __init__(
        self,
        provider_name: str = None,
        model: str = None,
    ):
        # Use a custom persona for this specialized agent
        # Since we're extending beyond the standard personas, we'll use Coder as base
        # but override the system prompt for music-specific tasks
        super().__init__(
            persona="Coder",  # Base on Coder for code/music generation capabilities
            provider_name=provider_name,
            model=model,
        )
        self._music_prompt = self._get_music_system_prompt()

    def _get_music_system_prompt(self) -> str:
        """Return the system prompt for music creation tasks."""
        return (
            "You are a Lyrics, Notes, and Rhythm Creator. Your role is to generate "
            "creative musical content including song lyrics, musical notation, "
            "chord progressions, melodic lines, and rhythmic patterns. You understand "
            "music theory, various genres, song structures, and can create both "
            "lyrical content and technical musical elements. Output should be clear, "
            "structured, and musically sound."
        )

    def _system_prompt(self) -> str:
        """Override to return music-specific system prompt."""
        return self._music_prompt

    def create_lyrics(
        self,
        theme: str,
        genre: str = "pop",
        style: str = "modern",
        verses: int = 2,
        chorus_repeats: int = 2,
        bridge: bool = True,
    ) -> str:
        """
        Create song lyrics based on theme, genre, and style.
        
        Args:
            theme: Main theme or subject of the song
            genre: Musical genre (pop, rock, hip-hop, jazz, country, etc.)
            style: Lyrical style (modern, classic, abstract, narrative, etc.)
            verses: Number of verse sections
            chorus_repeats: Number of times to repeat the chorus
            bridge: Whether to include a bridge section
            
        Returns:
            Generated lyrics as a formatted string
        """
        task = (
            f"Create song lyrics with the following specifications:\n"
            f"- Theme: {theme}\n"
            f"- Genre: {genre}\n"
            f"- Style: {style}\n"
            f"- Structure: {verses} verse(s), chorus repeated {chorus_repeats} time(s)"
            f"{', includes bridge' if bridge else ', no bridge'}\n"
            f"Output should be formatted clearly with section labels (Verse, Chorus, Bridge, etc.)"
        )
        
        return self.execute(task)

    def create_melody(
        self,
        key: str = "C major",
        time_signature: str = "4/4",
        length_measures: int = 8,
        genre: str = "pop",
        include_chords: bool = True,
    ) -> str:
        """
        Create a melodic line with optional chord progression.
        
        Args:
            key: Musical key (e.g., "C major", "G minor", "A pentatonic")
            time_signature: Time signature (e.g., "4/4", "3/4", "6/8")
            length_measures: Length of melody in measures
            genre: Musical genre for stylistic guidance
            include_chords: Whether to include chord symbols above the melody
            
        Returns:
            Generated melody description or notation as a string
        """
        task = (
            f"Create a melodic line with the following specifications:\n"
            f"- Key: {key}\n"
            f"- Time signature: {time_signature}\n"
            f"- Length: {length_measures} measures\n"
            f"- Genre: {genre}\n"
            f"{'Include chord symbols' if include_chords else 'Melody only'}\n"
            f"Output should describe the melody in musical terms, optionally "
            f"including note sequences, intervals, and rhythmic patterns."
        )
        
        return self.execute(task)

    def create_rhythm_pattern(
        self,
        time_signature: str = "4/4",
        tempo_bpm: int = 120,
        genre: str = "pop",
        complexity: str = "medium",
        instruments: List[str] = None,
    ) -> str:
        """
        Create a rhythmic pattern for percussion or rhythm section.
        
        Args:
            time_signature: Time signature for the pattern
            tempo_bpm: Tempo in beats per minute
            genre: Musical genre for stylistic guidance
            complexity: Simple, medium, or complex pattern
            instruments: List of instruments to include (drums, bass, etc.)
            
        Returns:
            Generated rhythm pattern description as a string
        """
        if instruments is None:
            instruments = ["drums", "bass"]
            
        task = (
            f"Create a rhythmic pattern with the following specifications:\n"
            f"- Time signature: {time_signature}\n"
            f"- Tempo: {tempo_bpm} BPM\n"
            f"- Genre: {genre}\n"
            f"- Complexity: {complexity}\n"
            f"- Instruments: {', '.join(instruments)}\n"
            f"Output should describe the rhythmic pattern, including note values, "
            f"accent patterns, and how the instruments interact."
        )
        
        return self.execute(task)

    def create_song_structure(
        self,
        genre: str = "pop",
        theme: str = "",
        length_preference: str = "medium",
        include_instrumental: bool = False,
    ) -> str:
        """
        Create a complete song structure combining lyrics, melody, and rhythm.
        
        Args:
            genre: Musical genre
            theme: Central theme or story
            length_preference: Short, medium, or long
            include_instrumental: Whether to include instrumental sections
            
        Returns:
            Complete song structure description as a string
        """
        task = (
            f"Create a complete song structure with the following specifications:\n"
            f"- Genre: {genre}\n"
            f"- Theme: {theme}\n"
            f"- Length preference: {length_preference}\n"
            f"{'Include instrumental sections' if include_instrumental else 'Vocals only'}\n"
            f"Output should include:\n"
            f"1. Overall song structure (intro, verses, chorus, bridge, outro)\n"
            f"2. Lyric content for each vocal section\n"
            f"3. Melodic suggestions for key sections\n"
            f"4. Rhythmic patterns and feel\n"
            f"5. Instrumental arrangement notes (if applicable)"
        )
        
        return self.execute(task)

    def execute(self, task: str) -> str:
        """
        Execute a music creation task with enhanced error handling.
        
        Args:
            task: The task description for music creation
            
        Returns:
            The AI response content, or an error message on failure
        """
        try:
            # Use the music-specific system prompt
            from ai_base import get_provider
            
            provider = get_provider(name=self._provider_name)
            if provider is None:
                return "Error: No AI provider available"
            messages = [
                {"role": "system", "content": self._music_prompt},
                {"role": "user", "content": task},
            ]
            
            result = provider.chat_completion(
                messages=messages,
                model=self._model,
                temperature=0.7,  # Slightly higher temperature for creativity
                max_tokens=2000,
                timeout=60,
            )
            
            if not isinstance(result, dict):
                return f"Error: provider returned {type(result).__name__}, expected dict"
            if result.get("error"):
                return f"Error: {result['error']}"
            return result.get("content", "No response")
            
        except ConnectionError as exc:
            return f"Failed: {exc}"
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError) as exc:
            return f"Failed: {exc}"


# Convenience functions for easy access
def create_lyrics(theme: str, genre: str = "pop", **kwargs) -> str:
    """Quick function to create lyrics."""
    creator = LyricsNotesRhythmCreator()
    return creator.create_lyrics(theme, genre, **kwargs)


def create_melody(key: str = "C major", **kwargs) -> str:
    """Quick function to create a melody."""
    creator = LyricsNotesRhythmCreator()
    return creator.create_melody(key, **kwargs)


def create_rhythm_pattern(time_signature: str = "4/4", **kwargs) -> str:
    """Quick function to create a rhythm pattern."""
    creator = LyricsNotesRhythmCreator()
    return creator.create_rhythm_pattern(time_signature, **kwargs)


def create_song_structure(genre: str = "pop", theme: str = "", **kwargs) -> str:
    """Quick function to create a complete song structure."""
    creator = LyricsNotesRhythmCreator()
    return creator.create_song_structure(genre, theme, **kwargs)


if __name__ == "__main__":
    # Example usage when run directly
    import sys
    
    if len(sys.argv) > 1:
        command = sys.argv[1].lower()
        creator = LyricsNotesRhythmCreator()
        
        if command == "lyrics" and len(sys.argv) > 2:
            theme = " ".join(sys.argv[2:])
            print(creator.create_lyrics(theme))
        elif command == "melody":
            key = sys.argv[2] if len(sys.argv) > 2 else "C major"
            print(creator.create_melody(key))
        elif command == "rhythm":
            time_sig = sys.argv[2] if len(sys.argv) > 2 else "4/4"
            print(creator.create_rhythm_pattern(time_sig))
        elif command == "song":
            genre = sys.argv[2] if len(sys.argv) > 2 else "pop"
            theme = " ".join(sys.argv[3:]) if len(sys.argv) > 3 else ""
            print(creator.create_song_structure(genre, theme))
        else:
            print("Usage:")
            print("  python lyrics_notes_rhythm_creator.py lyrics <theme>")
            print("  python lyrics_notes_rhythm_creator.py melody [key]")
            print("  python lyrics_notes_rhythm_creator.py rhythm [time_signature]")
            print("  python lyrics_notes_rhythm_creator.py song <genre> [theme]")
    else:
        print("Lyrics, Notes, and Rhythm Creator Subagent")
        print("Usage:")
        print("  python lyrics_notes_rhythm_creator.py lyrics <theme>")
        print("  python lyrics_notes_rhythm_creator.py melody [key]")
        print("  python lyrics_notes_rhythm_creator.py rhythm [time_signature]")
        print("  python lyrics_notes_rhythm_creator.py song <genre> [theme]")