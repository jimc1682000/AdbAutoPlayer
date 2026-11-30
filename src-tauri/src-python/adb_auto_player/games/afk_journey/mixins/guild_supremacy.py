"""AFK Journey Guild Supremacy Mixin."""

import logging
from time import sleep

from adb_auto_player.decorators import register_command, register_custom_routine_choice
from adb_auto_player.exceptions import GameTimeoutError
from adb_auto_player.models.decorators import GUIMetadata
from adb_auto_player.models.image_manipulation import CropRegions
from adb_auto_player.util import SummaryGenerator

from ..base import AFKJourneyBase
from ..gui_category import AFKJCategory


class GuildSupremacyMixin(AFKJourneyBase):
    """Guild Supremacy Mixin."""

    SUMMONING_TEMPLATE = "guild_supremacy/summoning.png"
    GUILD_SUPREMACY_TEMPLATE = "battle_modes/guild_supremacy.png"
    REINFORCE_SEAL_TEMPLATE = "guild_supremacy/reinforce_the_seal_first.png"
    CLAIM_TEMPLATE = "guild_supremacy/claim.png"
    RANKINGS_TEMPLATE = "guild_supremacy/rankings.png"
    RANKINGS_GIFT_TEMPLATE = "guild_supremacy/rankings_gift.png"
    HAND_TEMPLATE = "navigation/guild/hand.png"
    YESTERDAY_CONTRIBUTION_TEMPLATE = "guild_supremacy/yesterday_contribution.png"
    BATTLE_ENDED_TEMPLATE = "guild_supremacy/battle_ended.png"
    BATTLE_COUNT_ZERO_TEMPLATE = "guild_supremacy/battle_count_zero.png"
    COLLECTION_OBTAINED_TEMPLATE = "guild_supremacy/collection_obtained.png"

    @register_command(
        name="GuildSupremacy",
        gui=GUIMetadata(
            label="Guild Supremacy",
            category=AFKJCategory.GAME_MODES,
        ),
    )
    @register_custom_routine_choice(label="Guild Supremacy")
    def run_guild_supremacy(self) -> None:
        """Run Guild Supremacy boss battle."""
        self.start_up(device_streaming=False)
        if not self._enter_guild_supremacy():
            return
        self._battle()
        # Battle may unlock new progress rewards.
        self._claim_progress_rewards()
        logging.info("Guild Supremacy finished.")

    def _enter_guild_supremacy(self) -> bool:
        """Navigate to Guild Supremacy from Battle Modes.

        Returns:
            True if successfully entered, False if skipped.
        """
        logging.info("Entering Guild Supremacy...")

        if not self._navigate_to_guild_supremacy_boss():
            return False

        # Wait for either the contribution popup, boss screen, or season end.
        try:
            result = self.wait_for_any_template(
                templates=[
                    self.COLLECTION_OBTAINED_TEMPLATE,
                    self.YESTERDAY_CONTRIBUTION_TEMPLATE,
                    "battle/battle.png",
                    self.REINFORCE_SEAL_TEMPLATE,
                    self.HAND_TEMPLATE,
                ],
                timeout=10,
            )
            if result.template == self.COLLECTION_OBTAINED_TEMPLATE:
                logging.info("Guild Supremacy season ended. Dismissing.")
                self.press_back_button()  # Collection Obtained → guild map
                sleep(2)
                self.press_back_button()  # guild map → world
                sleep(2)
                return False
            if result.template == self.YESTERDAY_CONTRIBUTION_TEMPLATE:
                logging.debug("Dismissing Yesterday's Contribution popup.")
                self.press_back_button()  # popup → guild map
                sleep(2)
                self.press_back_button()  # guild map → world
                sleep(2)
                # Re-navigate from world to boss screen.
                if not self._navigate_to_guild_supremacy_boss():
                    return False
        except GameTimeoutError:
            pass

        # May have landed on guild map instead of boss screen.
        if not self._tap_hand_if_stuck():
            return False

        if not self._is_seal_reinforced():
            return False

        self._claim_progress_rewards()
        self._claim_rankings_rewards()

        return True

    def _navigate_to_guild_supremacy_boss(self) -> bool:
        """Navigate from current state to Guild Supremacy boss screen.

        Returns:
            True if successfully navigated, False if skipped.
        """
        self.navigate_to_battle_modes_screen()

        try:
            result = self._find_in_battle_modes(
                template=self.GUILD_SUPREMACY_TEMPLATE,
                timeout_message="Guild Supremacy not found on Battle Modes screen.",
            )
        except GameTimeoutError:
            logging.warning("Guild Supremacy not found on Battle Modes screen.")
            return False

        # Check if still in summoning phase.
        if self.game_find_template_match(self.SUMMONING_TEMPLATE):
            logging.info("Still summoning Guild Boss, skipping.")
            return False

        self._tap_till_template_disappears(result.template)
        sleep(3)
        return True

    def _tap_hand_if_stuck(self) -> bool:
        """Tap the hand icon if stuck on guild map instead of boss screen.

        Returns:
            True if on boss screen (or no hand found), False if stuck on map.
        """
        hand = self.game_find_template_match(self.HAND_TEMPLATE)
        if not hand:
            return True

        logging.debug("Stuck on guild map, tapping hand icon...")
        self.tap(hand)
        sleep(3)

        # Dismiss any stage-clear popup that may appear after tapping hand.
        if not self.handle_popup_messages():
            tap_to_close = self.game_find_template_match("tap_to_close.png")
            if tap_to_close:
                self.tap(tap_to_close)
                sleep(2)

        # Verify we reached the boss screen.
        try:
            self.wait_for_any_template(
                templates=[
                    "battle/battle.png",
                    self.REINFORCE_SEAL_TEMPLATE,
                    self.CLAIM_TEMPLATE,
                ],
                timeout=5,
            )
            return True
        except GameTimeoutError:
            logging.info("Could not reach boss screen, season may have ended.")
            self.press_back_button()
            sleep(2)
            return False

    def _is_seal_reinforced(self) -> bool:
        """Check if the seal has been reinforced.

        Returns:
            True if reinforced (can battle), False if not yet reinforced.
        """
        if self.game_find_template_match(self.REINFORCE_SEAL_TEMPLATE):
            logging.info("Seal not reinforced yet, skipping.")
            self.press_back_button()
            sleep(2)
            return False
        return True

    def _claim_progress_rewards(self) -> None:
        """Claim progress milestone rewards if available."""
        claim = self.game_find_template_match(self.CLAIM_TEMPLATE)
        if claim is None:
            return

        logging.info("Claiming progress rewards...")
        self.tap(claim)
        sleep(2)
        self._dismiss_popup()

    def _claim_rankings_rewards(self) -> None:
        """Tap Rankings button to claim rewards if gift icon is present."""
        gift = self.game_find_template_match(
            self.RANKINGS_GIFT_TEMPLATE,
            crop_regions=CropRegions(left=0.8, bottom=0.8),
        )
        if gift is None:
            return

        rankings = self.game_find_template_match(self.RANKINGS_TEMPLATE)
        if rankings is None:
            return

        logging.info("Claiming rankings rewards...")
        self.tap(rankings)
        sleep(2)
        self._dismiss_popup()
        sleep(3)

        # Return from rankings screen to boss screen.
        self.press_back_button()

    def _dismiss_popup(self) -> None:
        """Dismiss a popup via tap_to_close or tapping center."""
        if not self.handle_popup_messages():
            tap_to_close = self.game_find_template_match("tap_to_close.png")
            if tap_to_close:
                self.tap(tap_to_close)
                sleep(2)

    def _has_battle_remaining(self) -> bool:
        """Check if there are battles remaining via template match.

        Returns:
            True if battles remain, False if 0/1 detected.
        """
        match = self.game_find_template_match(
            self.BATTLE_COUNT_ZERO_TEMPLATE,
            crop_regions=CropRegions(top="85%"),
        )
        if match:
            logging.info("Battle count: 0/1, no battles remaining.")
            return False
        logging.info("Battle count: 1/1, battle available.")
        return True

    def _battle(self) -> None:
        """Execute the boss battle."""
        try:
            logging.debug("Entering battle.")
            start = self.wait_for_template(
                template="battle/battle.png",
                timeout=self.MIN_TIMEOUT,
                timeout_message="Failed to find Battle button.",
            )

            if not self._has_battle_remaining():
                logging.info("No battles remaining (0/1), skipping.")
                return

            self.tap(start)
            sleep(2)

            logging.debug("Skipping battle.")
            skip = self.wait_for_template(
                template="guild_supremacy/skip.png",
                timeout=self.MIN_TIMEOUT,
                timeout_message="Failed to find Skip button.",
            )
            self.tap(skip)

            # Wait for "BATTLE ENDED" screen then dismiss it.
            self.wait_for_template(
                template=self.BATTLE_ENDED_TEMPLATE,
                timeout=30,
                timeout_message="BATTLE ENDED screen not found.",
            )
            self.press_back_button()
            sleep(2)

            SummaryGenerator.increment("Guild Supremacy", "Battles")
        except GameTimeoutError as fail:
            logging.error(fail)
