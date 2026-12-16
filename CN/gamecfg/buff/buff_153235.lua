return {
	{},
	{},
	{},
	{},
	{},
	{},
	{},
	{},
	{},
	{},
	init_effect = "",
	name = "回复效果",
	time = 5.2,
	picture = "",
	desc = "回复效果",
	stack = 1,
	id = 153235,
	icon = 153230,
	last_effect = "Health",
	effect_list = {
		{
			type = "BattleBuffCastSkill",
			trigger = {
				"onUpdate"
			},
			arg_list = {
				quota = 5,
				initialCD = true,
				time = 1,
				skill_id = 153233,
				target = "TargetSelf"
			}
		}
	}
}
