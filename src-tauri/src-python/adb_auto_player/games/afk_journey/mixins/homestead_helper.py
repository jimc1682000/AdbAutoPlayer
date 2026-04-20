"""Homestead helper mixin."""

import logging
import math
import os
import re
from time import sleep

import cv2
from adb_auto_player.decorators import register_command, register_custom_routine_choice
from adb_auto_player.exceptions import GameTimeoutError
from adb_auto_player.games.afk_journey.base import AFKJourneyBase
from adb_auto_player.games.afk_journey.gui_category import AFKJCategory
from adb_auto_player.image_manipulation import Color, ColorFormat
from adb_auto_player.models.decorators import GUIMetadata
from adb_auto_player.models.geometry import Point
from adb_auto_player.models.image_manipulation import CropRegions
from adb_auto_player.ocr import PSM, TesseractBackend, TesseractConfig
from adb_auto_player.util import SummaryGenerator


class HomesteadHelperMixin(AFKJourneyBase):
    """Homestead helper mixin."""

    # Templates — homestead main screen.
    HOMESTEAD_OVERVIEW_CHECK_TEMPLATE = "homestead/homestead_overview_check.png"

    # Templates — Requests page.
    REQUESTS_ENTRY_TEMPLATE = "homestead/order_requests.png"
    NAVIGATE_TO_CRAFTING_TEMPLATE = "homestead/missing_item_navigate_to_crafting.png"
    GIVE_UP_TEMPLATE = "homestead/order_page_give_up.png"
    INSUFFICIENT_RESOURCES_TEMPLATE = "homestead/insufficient_resources.png"

    # Templates — homestead.
    HARVEST_ALL_TEMPLATE = "homestead/harvest_all.png"

    # Templates — crafting workshop.
    CRAFTING_DECK_TEMPLATE = "homestead/deck_in_crafting_page.png"
    CRAFTING_X1_TEMPLATE = "homestead/crafting_x1.png"
    CRAFTING_X5_TEMPLATE = "homestead/crafting_x5.png"
    CRAFTING_X10_TEMPLATE = "homestead/crafting_x10.png"

    # Templates — star rewards.
    SMALL_REWARDS_CHECKED_TEMPLATE = "homestead/small_rewards_checked.png"
    STAR_DAILY_REWARDS_TEMPLATE = "homestead/star_daily_rewards.png"
    REWARDS_OBTAINED_TEMPLATE = "homestead/rewards_obtained.png"

    # Timeouts.
    REQUESTS_PAGE_TIMEOUT = 10.0
    CRAFTING_PAGE_TIMEOUT = 15.0
    # Character must physically walk to the processing building before the
    # crafting UI opens, so this needs a longer timeout than the workshop.
    PROCESSING_BUILDING_TIMEOUT = 30.0
    CRAFTING_ANIMATION_WAIT = 7

    # Loop control.
    MAX_CRAFTING_FAILURES = 2
    MAX_OCR_FALLBACKS = 30
    # Two "> arrows" on the insufficient-resources popup means raw materials
    # are missing (harvest path); one arrow means only processed materials
    # are missing (processing building path).
    MIN_ARROWS_FOR_HARVEST = 2

    # Requests page controls.
    QUICK_SELECT_POINT = Point(540, 1620)

    # Crafting controls.
    CRAFT_ITEM_POINT = Point(530, 1700)
    CRAFTING_STOCK_SLICE = (923, 915, 80, 50)
    CRAFTING_REQUEST_SLICE = (953, 975, 50, 50)

    POPUP_DISMISS_POINT = Point(540, 1800)

    # Processing building controls (Ore Refinery / Lumbermill / Essence Crucible).
    PROCESSING_MAX_TEMPLATE = "homestead/max_count.png"
    PROCESSING_ACTION_BUTTON = Point(564, 1795)

    @register_command(
        name="HomesteadOrdersHelper",
        gui=GUIMetadata(
            label="Homestead Orders Helper",
            category=AFKJCategory.GAME_MODES,
        ),
    )
    @register_custom_routine_choice(label="Homestead Orders Helper")
    def run_homestead_orders(self) -> None:
        """Navigate through NPC requests to craft and fulfill orders."""
        self.start_up()
        self.navigate_to_homestead()

        if not self._enter_requests_page():
            logging.error("Failed to enter Requests page.")
            return

        crafted_total = self._run_orders_loop()

        # Collect daily star rewards before leaving.
        self.navigate_to_homestead()
        if self._enter_requests_page():
            self.get_star_rewards()

        self._return_to_homestead()
        logging.info("Total items crafted: %d", crafted_total)

    def _run_orders_loop(self) -> int:
        """Run the main homestead orders crafting loop.

        Returns:
            Total number of items crafted.
        """
        state: dict[str, int | bool] = {
            "crafted_total": 0,
            "harvest_used": False,
            "processing_used": False,
            "crafting_failures": 0,
            "ocr_fallback_count": 0,
        }

        while state["crafting_failures"] < self.MAX_CRAFTING_FAILURES:
            if state["ocr_fallback_count"] >= self.MAX_OCR_FALLBACKS:
                logging.warning(
                    "OCR fallback used %d times consecutively; stopping.",
                    state["ocr_fallback_count"],
                )
                break
            if not self._ensure_has_request():
                logging.info("No more requests.")
                break
            if not self._run_one_order(state):
                break

        if state["crafting_failures"] >= self.MAX_CRAFTING_FAILURES:
            logging.warning("Crafting failed twice in a row; stopping.")
        return int(state["crafted_total"])

    def _run_one_order(self, state: dict) -> bool:
        """Run one order iteration and update state.

        Returns False when the outer loop should terminate.
        """
        self.tap(self.QUICK_SELECT_POINT)
        sleep(2)

        crafted, action, should_stop = self._process_single_order(
            harvest_used=bool(state["harvest_used"]),
            processing_used=bool(state["processing_used"]),
        )
        if should_stop:
            return False
        return self._apply_order_result(state, crafted, action)

    def _apply_order_result(
        self, state: dict, crafted: int, action: str | None
    ) -> bool:
        """Apply the result of a single order; returns False to break outer loop."""
        if action == "delivered":
            state["crafting_failures"] = 0
            state["ocr_fallback_count"] = 0
            # Reset per-order flag; different orders may need different
            # processing buildings (kitchen / forge / alchemy workshop).
            # harvest_used stays True — harvest all is once per run.
            state["processing_used"] = False
            return True

        if action == "harvest":
            state["harvest_used"] = True
        elif action == "processing":
            state["processing_used"] = True
        elif action == "ocr_fallback":
            state["ocr_fallback_count"] += 1
            state["crafted_total"] += crafted
        else:
            state["crafting_failures"] = (
                0 if crafted > 0 else state["crafting_failures"] + 1
            )
            if crafted > 0:
                state["ocr_fallback_count"] = 0
            state["crafted_total"] += crafted

        if action not in ("harvest", "processing"):
            self.navigate_to_homestead()
        if not self._enter_requests_page():
            logging.error("Failed to re-enter Requests page.")
            return False
        return True

    def _ensure_has_request(self) -> bool:
        """Ensure we're on the Requests page with an active request."""
        if self._has_homestead_request():
            return True
        logging.info("No active request; re-entering Requests page...")
        self.navigate_to_homestead()
        if not self._enter_requests_page():
            return False
        return self._has_homestead_request()

    def _process_single_order(
        self,
        *,
        harvest_used: bool,
        processing_used: bool,
    ) -> tuple[int, str | None, bool]:
        """Process a single order after Quick Select has been tapped.

        Returns:
            (crafted, action, should_stop):
                action is "delivered", "harvest", "processing", or None.
                should_stop is True when the outer loop should terminate.
        """
        if not self.game_find_template_match(
            template=self.INSUFFICIENT_RESOURCES_TEMPLATE,
        ):
            # Resources sufficient — tap "Delivered" and dismiss popup.
            logging.info("Resources sufficient; tapping Delivered...")
            self._deliver_order()
            return 0, "delivered", False

        navigate_arrow = self.game_find_template_match(
            template=self.NAVIGATE_TO_CRAFTING_TEMPLATE,
        )
        if navigate_arrow is None:
            logging.info("Insufficient resources with no crafting option; stopping.")
            return 0, None, True

        # Insufficient resources — go to workshop and craft.
        logging.info("Insufficient resources; navigating to workshop...")
        crafted, action = self._enter_workshop_and_craft(
            navigate_arrow=navigate_arrow,
            harvest_used=harvest_used,
            processing_used=processing_used,
        )
        return crafted, action, False

    ############################## Requests Page ##############################

    def _enter_requests_page(self) -> bool:
        """Enter the Requests page from the homestead main screen."""
        sleep(1)
        requests_icon = self.game_find_template_match(
            template=self.REQUESTS_ENTRY_TEMPLATE,
        )
        if requests_icon is None:
            return False

        self.tap(requests_icon)
        sleep(2)

        try:
            self.wait_for_template(
                template=self.GIVE_UP_TEMPLATE,
                timeout=self.REQUESTS_PAGE_TIMEOUT,
                timeout_message="Requests page did not load.",
            )
            return True
        except GameTimeoutError:
            return False

    def _harvest_raw_materials(self) -> None:
        """Handle insufficient raw materials during crafting.

        Tap the first '>' to navigate to field, harvest all resources.
        Caller is responsible for re-navigating afterwards.
        """
        navigate_arrow = self.game_find_template_match(
            template=self.NAVIGATE_TO_CRAFTING_TEMPLATE,
        )
        if navigate_arrow is None:
            logging.warning("No navigate arrow found on insufficient resources popup.")
            self.press_back_button()
            sleep(1)
            return

        self.tap(navigate_arrow)
        sleep(3)

        try:
            harvest_btn = self.wait_for_template(
                template=self.HARVEST_ALL_TEMPLATE,
                timeout=self.REQUESTS_PAGE_TIMEOUT,
                timeout_message="Harvest All button not found.",
            )
            logging.info("Harvesting all...")
            self.tap(harvest_btn)
            sleep(3)
        except GameTimeoutError:
            logging.warning("Harvest All button not found.")

    def _produce_at_processing_building(self) -> None:
        """Navigate to a processing building and produce max materials.

        Handles Ore Refinery (Smelt), Lumbermill (Shape),
        and Essence Crucible (Refine). Expects the insufficient resources
        popup with a > arrow to be visible.
        Caller is responsible for re-navigating afterwards.
        """
        navigate_arrow = self.game_find_template_match(
            template=self.NAVIGATE_TO_CRAFTING_TEMPLATE,
        )
        if navigate_arrow is None:
            logging.warning("No navigate arrow found for processing building.")
            self.press_back_button()
            sleep(1)
            return

        self.tap(navigate_arrow)
        sleep(3)

        # Tap >>| to maximize production quantity.
        # Wait as long as workshop crafting page does; the navigation animation
        # can take several seconds before the button becomes tappable.
        try:
            max_btn = self.wait_for_template(
                template=self.PROCESSING_MAX_TEMPLATE,
                timeout=self.PROCESSING_BUILDING_TIMEOUT,
                timeout_message="Max count button not found in processing building.",
            )
        except GameTimeoutError:
            logging.warning("Max count button not found in processing building.")
            self.press_back_button()
            sleep(2)
            return

        self.tap(max_btn)
        sleep(1)

        # Tap the green action button (Smelt/Shape/Refine).
        self.tap(self.PROCESSING_ACTION_BUTTON)
        sleep(3)

        # Dismiss Rewards Obtained popup.
        if self.game_find_template_match(template=self.REWARDS_OBTAINED_TEMPLATE):
            self.tap(self.POPUP_DISMISS_POINT)
            sleep(2)

        # Return to homestead main screen.
        self.press_back_button()
        sleep(2)

    def _deliver_order(self) -> None:
        """Tap 'Delivered' button and dismiss the reward popup."""
        sleep(1)
        self.tap(self.QUICK_SELECT_POINT)
        sleep(2)
        # Dismiss full-page reward popup.
        if not self.handle_popup_messages():
            self.tap(self.POPUP_DISMISS_POINT)
            sleep(1)
        SummaryGenerator.increment("Homestead Orders Helper", "Orders Sold")

    STAR_REWARDS_TAP_POINT = Point(292, 145)

    def get_star_rewards(self) -> None:
        """Collect available Daily Delivered Star Rewards on the Requests page."""
        logging.info("Checking for daily star rewards...")

        if self.game_find_template_match(
            template=self.SMALL_REWARDS_CHECKED_TEMPLATE,
            crop_regions=CropRegions(bottom="90%", right="50%"),
        ):
            logging.info("Star rewards already claimed.")
            return

        self.tap(self.STAR_REWARDS_TAP_POINT)
        sleep(2)

        if self.game_find_template_match(
            template=self.REWARDS_OBTAINED_TEMPLATE,
        ):
            logging.info("Star rewards collected.")
            self.tap(self.POPUP_DISMISS_POINT)
            sleep(1)
            SummaryGenerator.increment(
                "Homestead Orders Helper", "Star Rewards Collected"
            )
            return

        if self.game_find_template_match(
            template=self.STAR_DAILY_REWARDS_TEMPLATE,
        ):
            logging.info("No rewards to claim.")
            # "No rewards" popup cannot be dismissed with back button;
            # must tap the bottom-center "tap to exit" area.
            self.tap(self.POPUP_DISMISS_POINT)
            sleep(1)
            return

        self.press_back_button()
        sleep(1)

    ############################## Workshop Crafting ##############################

    def _enter_workshop_and_craft(
        self,
        *,
        navigate_arrow: object,
        harvest_used: bool = False,
        processing_used: bool = False,
    ) -> tuple[int, str | None]:
        """Navigate from insufficient-resources popup to workshop and craft.

        Returns:
            tuple[int, str | None]: (items crafted, action taken).
            Action is "harvest", "processing", or None.
        """
        self.tap(navigate_arrow)
        sleep(2)

        if not self._wait_for_workshop():
            logging.warning("Workshop did not appear; returning.")
            return 0, None

        multiplier = self._ensure_x10_multiplier()
        sleep(2)  # Wait for UI to settle after multiplier change.
        return self._craft_until_fulfilled(
            multiplier=multiplier,
            harvest_used=harvest_used,
            processing_used=processing_used,
        )

    def _ensure_x10_multiplier(self) -> int:
        """Ensure crafting multiplier is set to x10.

        Cycle: x1 -> x5 -> x10 -> x1. Detects current state and taps
        the required number of times to reach x10.

        Returns:
            int: The active multiplier (1, 5, or 10).
        """
        if self.game_find_template_match(template=self.CRAFTING_X10_TEMPLATE):
            logging.debug("Multiplier already x10.")
            return 10

        x1_btn = self.game_find_template_match(template=self.CRAFTING_X1_TEMPLATE)
        if x1_btn is not None:
            # x1 -> x5 -> x10 (tap twice)
            logging.info("Multiplier is x1; switching to x10.")
            self.tap(x1_btn)
            sleep(1)
            self.tap(x1_btn)
            sleep(1)
            return 10

        x5_btn = self.game_find_template_match(template=self.CRAFTING_X5_TEMPLATE)
        if x5_btn is not None:
            # x5 -> x10 (tap once)
            logging.info("Multiplier is x5; switching to x10.")
            self.tap(x5_btn)
            sleep(1)
            return 10

        logging.warning("Could not detect multiplier; defaulting to x1.")
        return 1

    def _craft_until_fulfilled(
        self,
        *,
        multiplier: int = 1,
        harvest_used: bool = False,
        processing_used: bool = False,
    ) -> tuple[int, str | None]:
        """Craft items in the workshop until Stock meets Request.

        Returns:
            tuple[int, str | None]: (items crafted, action taken).
            Action is "harvest", "processing", or None.
        """
        ocr = TesseractBackend(
            config=TesseractConfig(
                psm=PSM.SINGLE_WORD,
                char_whitelist="0123456789",
            )
        )

        stock_count, request_count = self._get_crafting_counts(ocr)
        if stock_count is None or request_count is None:
            logging.warning(
                "OCR failed for crafting counts (stock=%s, request=%s); "
                "falling back to a single x%d craft.",
                stock_count,
                request_count,
                multiplier,
            )
            return self._single_craft_fallback(
                multiplier=multiplier,
                harvest_used=harvest_used,
                processing_used=processing_used,
            )

        needed = request_count - stock_count
        if needed <= 0:
            logging.info("Stock already meets request; no crafting needed.")
            return 0, None

        taps = math.ceil(needed / multiplier)
        total_craft = taps * multiplier
        logging.info(
            "Crafting %d items in %d taps x%d"
            " (stock=%d, request=%d, craft=%d, estimated_stock=%d).",
            needed,
            taps,
            multiplier,
            stock_count,
            request_count,
            total_craft,
            stock_count + total_craft,
        )

        for i in range(taps):
            self.tap(self.CRAFT_ITEM_POINT)
            sleep(2)

            # Check if insufficient raw materials popup appeared.
            if self.game_find_template_match(
                template=self.INSUFFICIENT_RESOURCES_TEMPLATE,
            ):
                return self._handle_mid_craft_insufficient(
                    crafted_so_far=i * multiplier,
                    harvest_used=harvest_used,
                    processing_used=processing_used,
                )

            if not self._wait_for_crafting_ready():
                logging.warning("Crafting blocked (e.g. stamina depleted); stopping.")
                return 0, None

        actual_crafted = taps * multiplier
        SummaryGenerator.increment(
            "Homestead Orders Helper", "Items Crafted", actual_crafted
        )
        return actual_crafted, None

    def _single_craft_fallback(
        self,
        *,
        multiplier: int,
        harvest_used: bool,
        processing_used: bool,
    ) -> tuple[int, str | None]:
        """Fallback when OCR cannot read stock/request counts.

        A single x10 craft usually produces enough items to fulfill the order,
        so performing one craft tap is safer than skipping the order.
        """
        self.tap(self.CRAFT_ITEM_POINT)
        sleep(2)

        if self.game_find_template_match(
            template=self.INSUFFICIENT_RESOURCES_TEMPLATE,
        ):
            return self._handle_mid_craft_insufficient(
                crafted_so_far=0,
                harvest_used=harvest_used,
                processing_used=processing_used,
            )

        if not self._wait_for_crafting_ready():
            logging.warning("Crafting blocked (e.g. stamina depleted); stopping.")
            return 0, None

        SummaryGenerator.increment(
            "Homestead Orders Helper", "Items Crafted", multiplier
        )
        return multiplier, "ocr_fallback"

    def _handle_mid_craft_insufficient(
        self,
        *,
        crafted_so_far: int,
        harvest_used: bool,
        processing_used: bool,
    ) -> tuple[int, str | None]:
        """Handle insufficient-resources popup during crafting.

        Returns:
            tuple[int, str | None]: (items crafted, action taken).
            Action is "harvest", "processing", or None if blocked.
        """
        SummaryGenerator.increment(
            "Homestead Orders Helper", "Items Crafted", crafted_so_far
        )

        # Count > arrows: 2 = harvest + building, 1 = building only.
        arrows = self.find_all_template_matches(
            template=self.NAVIGATE_TO_CRAFTING_TEMPLATE,
        )
        arrow_count = len(arrows) if arrows else 0

        if arrow_count >= self.MIN_ARROWS_FOR_HARVEST and not harvest_used:
            logging.info("Raw materials insufficient; harvesting...")
            self._harvest_raw_materials()
            return crafted_so_far, "harvest"

        if not processing_used:
            logging.info(
                "Processed materials insufficient; navigating to processing building..."
            )
            self._produce_at_processing_building()
            return crafted_so_far, "processing"

        logging.info("Insufficient resources; harvest and processing already used.")
        return crafted_so_far, None

    def _wait_for_crafting_ready(self, max_attempts: int = 10) -> bool:
        """Wait for crafting animation to complete.

        Returns:
            bool: True if crafting deck reappeared, False if timed out.
        """
        sleep(self.CRAFTING_ANIMATION_WAIT)

        for _ in range(max_attempts):
            if self.game_find_template_match(
                template=self.CRAFTING_DECK_TEMPLATE,
            ):
                return True
            sleep(3)
        logging.warning("Crafting deck not detected after %ds.", max_attempts * 3)
        # Dismiss possible blocking popup (e.g. Stamina Bundle purchase page).
        self.tap(self.POPUP_DISMISS_POINT)
        sleep(2)
        return False

    def _wait_for_workshop(self) -> bool:
        """Wait for the crafting workshop, dismissing popups each iteration."""
        max_attempts = int(self.CRAFTING_PAGE_TIMEOUT / 2)
        for _ in range(max_attempts):
            if self.game_find_template_match(template=self.CRAFTING_DECK_TEMPLATE):
                return True
            self.handle_popup_messages()
            sleep(2)
        return False

    def _has_homestead_request(self) -> bool:
        """Check if we are on the Requests page with an active request.

        Uses the Give Up template as a proxy — it is only visible when
        an NPC request is displayed (and Quick Select is available).
        """
        return self.game_find_template_match(template=self.GIVE_UP_TEMPLATE) is not None

    ############################## Helper Functions ##############################

    def _is_homestead_page(self) -> bool:
        """Check if currently on the homestead main screen."""
        return (
            self.game_find_template_match(template=self.REQUESTS_ENTRY_TEMPLATE)
            is not None
            or self.game_find_template_match(
                template=self.HOMESTEAD_OVERVIEW_CHECK_TEMPLATE
            )
            is not None
        )

    def _return_to_homestead(self, max_attempts: int = 10) -> None:
        """Press back repeatedly until reaching the homestead main screen."""
        for _ in range(max_attempts):
            if self._is_homestead_page():
                return
            self.press_back_button()
            sleep(2)
        logging.warning(
            "Failed to return to homestead after %d attempts.", max_attempts
        )

    def _get_crafting_counts(
        self,
        ocr: TesseractBackend,
    ) -> tuple[int | None, int | None]:
        screenshot = self.get_screenshot()
        stock_count = self._ocr_number_from_slice(
            screenshot,
            self.CRAFTING_STOCK_SLICE,
            ocr,
        )
        request_count = self._ocr_number_from_slice(
            screenshot,
            self.CRAFTING_REQUEST_SLICE,
            ocr,
        )
        if stock_count is None or request_count is None:
            self._save_debug_crops(screenshot)
        return stock_count, request_count

    DEBUG_DIR = "/tmp/adb_auto_player_debug"

    def _save_debug_crops(self, screenshot) -> None:
        """Save debug images when OCR fails on crafting counts."""
        try:
            os.makedirs(self.DEBUG_DIR, exist_ok=True)
            cv2.imwrite(
                f"{self.DEBUG_DIR}/homestead_crafting_screenshot.png", screenshot
            )
            sx, sy, sw, sh = self.CRAFTING_STOCK_SLICE
            cv2.imwrite(
                f"{self.DEBUG_DIR}/homestead_crafting_stock_crop.png",
                screenshot[sy : sy + sh, sx : sx + sw],
            )
            rx, ry, rw, rh = self.CRAFTING_REQUEST_SLICE
            cv2.imwrite(
                f"{self.DEBUG_DIR}/homestead_crafting_request_crop.png",
                screenshot[ry : ry + rh, rx : rx + rw],
            )
            logging.debug("Debug images saved to %s/", self.DEBUG_DIR)
        except Exception as e:
            logging.debug("Failed to save debug images: %s", e)

    def _ocr_number_from_slice(
        self,
        image,
        region: tuple[int, int, int, int],
        ocr: TesseractBackend,
    ) -> int | None:
        x, y, width, height = region
        crop = image[y : y + height, x : x + width]
        if crop.size == 0:
            return None
        gray = Color.to_grayscale(crop, ColorFormat.BGR)
        # Upscale 3x before thresholding — Tesseract otherwise reads
        # thin "1"s as "l" or "u" at the native crop size.
        h, w = gray.shape
        gray = cv2.resize(gray, (w * 3, h * 3), interpolation=cv2.INTER_CUBIC)
        # Invert so digits become black on white (Tesseract expects this).
        _, thresholded = cv2.threshold(
            gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU
        )
        text = ocr.extract_text(thresholded)
        digits = re.findall(r"\d+", text)
        if not digits:
            return None
        return int("".join(digits))
