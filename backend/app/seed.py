from .database import session_factory
from .seeding.access import seed_access
from .seeding.characters import seed_characters
from .seeding.content import seed_prompts, seed_songs, seed_storyboard_options
from .seeding.model_catalog import seed_models


async def seed_system_data() -> None:
    async with session_factory() as session:
        await seed_access(session)
        await seed_models(session)
        await seed_characters(session)
        await seed_songs(session)
        await seed_prompts(session)
        await seed_storyboard_options(session)
        await session.commit()
