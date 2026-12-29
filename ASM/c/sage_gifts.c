#include <stdbool.h>
#include "get_items.h"
#include "z64.h"

int num_to_bits[16] = { 0, 1, 1, 2, 1, 2, 2, 3,
                        1, 2, 2, 3, 2, 3, 3, 4 };

// https://www.geeksforgeeks.org/count-set-bits-in-an-integer/
unsigned int countSetBitsRec(unsigned int num)
{
    int nibble = 0;
    if (0 == num)
        return num_to_bits[0];

    // Find last nibble
    nibble = num & 0xf;

    // Use pre-stored values to find count
    // in last nibble plus recursively add
    // remaining nibbles.
    return num_to_bits[nibble] + countSetBitsRec(num >> 4);
}

// Ice Cavern Song at Entrance (SC64 fork): the song Sheik teaches in the Ice Cavern (delayed item 0x22,
// the location's own override entry) is given when the player enters the Ice Cavern. The front end
// writes the quest bit of that song here; 0xFF = setting off. Having the song ends it, so it comes once.
uint8_t ICE_CAVERN_SONG_QUEST_BIT = 0xFF;

void give_ice_cavern_song() {
    if (
        ICE_CAVERN_SONG_QUEST_BIT < 32
        && z64_file.game_mode == 0 // normal gameplay
        && z64_game.scene_index == 0x0009 // current scene: Ice Cavern
        && !(z64_file.quest_items & (1 << ICE_CAVERN_SONG_QUEST_BIT))
    ) {
        push_delayed_item(0x22); // pending items are not queued twice
    }
}

uint8_t GANON_BOSS_KEY_CONDITION = 0;
uint16_t GANON_BOSS_KEY_CONDITION_COUNT = 0;
void give_sage_gifts() {
    give_ice_cavern_song();

    // ToT Reward from Rauru

    if (
        z64_file.game_mode == 0 // normal gameplay
        && z64_game.scene_index == 0x0043 // current scene: Temple of Time
        && z64_game.room_index == 0x00 // current room: Master Sword chamber
        && !(z64_file.event_chk_inf[4] & 0x0020) // flag not already set
    ) {
        push_delayed_item(0x04);
        z64_file.event_chk_inf[4] |= 0x0020;
    }

    // Gift from Sages

    if (z64_file.game_mode == 0 && GANON_BOSS_KEY_CONDITION && !z64_file.dungeon_items[10].boss_key) {
        bool give_boss_key = false;
        switch (GANON_BOSS_KEY_CONDITION) {
            case 1: // Medallions
                if (countSetBitsRec(z64_file.quest_items & 0x3F) >= GANON_BOSS_KEY_CONDITION_COUNT)
                    give_boss_key = true;
                break;
            case 2: // Dungeons
                if (countSetBitsRec(z64_file.quest_items & 0x1C003F) >= GANON_BOSS_KEY_CONDITION_COUNT)
                    give_boss_key = true;
                break;
            case 3: // Stones
                if (countSetBitsRec(z64_file.quest_items & 0x1C0000) >= GANON_BOSS_KEY_CONDITION_COUNT)
                    give_boss_key = true;
                break;
            case 4: // Tokens
                if (z64_file.gs_tokens >= GANON_BOSS_KEY_CONDITION_COUNT)
                    give_boss_key = true;
                break;
            case 5: // Hearts
                if (z64_file.energy_capacity >= GANON_BOSS_KEY_CONDITION_COUNT)
                    give_boss_key = true;
                break;
            case 6: // Specific Rewards
                if ((((z64_file.quest_items & 0x0000003F) | ((z64_file.quest_items & 0x001C0000) >> 0xC)) & GANON_BOSS_KEY_CONDITION_COUNT) == GANON_BOSS_KEY_CONDITION_COUNT)
                    give_boss_key = true;
                break;
        }

        if (give_boss_key) {
            push_delayed_item(0x03);
        }
    }
}
