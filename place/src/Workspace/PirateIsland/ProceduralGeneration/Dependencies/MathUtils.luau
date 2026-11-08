--!strict
-- generationId: 459fef3c-cf50-45db-9f46-5f8428395dbc
local CSG = require(script.Dependencies.ConstructiveSolidGeometry)
local GP = require(script.Dependencies.GeometryPrimitives)
local SO = require(script.Dependencies.SmartObject)
local MU = require(script.Dependencies.MathUtils)


local PirateIsland = {}

type Parameters = {
	Size: Vector3,
	Attributes: {
		ColorOcean: Color3?,
		ColorSand: Color3?,
		ColorRock: Color3?,
		ColorGrass: Color3?,
		ColorWaterfall: Color3?,
		ColorCave: Color3?,
		ColorPillar: Color3?,
		ColorWood: Color3?,
		ColorLeaf: Color3?,
	},
}
local startTime = 0
local timerThread : thread = task.spawn(function()
while true do
	if not script:IsDescendantOf(game) then
		startTime = 0
		return
	end
	if startTime > 0 then
		local elapsed = tick() - startTime
		print("[ProceduralModel] " .. script:GetFullName() .. " rendering... " .. string.format("%.0f", elapsed) .. " seconds")
	end
	task.wait(3)
end
end)
script.Destroying:Connect(function()
	task.cancel(timerThread)
end)

PirateIsland.OnGenerate = function(parameters: Parameters, targetContainer: Instance)
	-- Timer setup
	startTime = tick()

	local island = GP.model("PirateIsland", nil)-- Fix orientation of the model
	island.WorldPivot = CFrame.identity
	
	
	-- REQUIRED ATTRIBUTES
	local smartWidth  = parameters.Size.X
	local smartHeight = parameters.Size.Y
	local smartDepth  = parameters.Size.Z
	
	local sX = smartWidth / 40
	local sY = smartHeight / 25
	local sZ = smartDepth / 40
	
	-- SEMANTIC PARAMETERS
	local colorOcean     = parameters.Attributes.ColorOcean or Color3.fromRGB(60, 180, 220)
	local colorSand      = parameters.Attributes.ColorSand or Color3.fromRGB(245, 220, 150)
	local colorRock      = parameters.Attributes.ColorRock or Color3.fromRGB(80, 80, 85)
	local colorGrass     = parameters.Attributes.ColorGrass or Color3.fromRGB(130, 210, 60)
	local colorWaterfall = parameters.Attributes.ColorWaterfall or Color3.fromRGB(160, 230, 255)
	local colorCave      = parameters.Attributes.ColorCave or Color3.fromRGB(20, 25, 30)
	local colorPillar    = parameters.Attributes.ColorPillar or Color3.fromRGB(140, 140, 145)
	local colorWood      = parameters.Attributes.ColorWood or Color3.fromRGB(130, 80, 45)
	local colorLeaf      = parameters.Attributes.ColorLeaf or Color3.fromRGB(40, 160, 50)
	
	-- TOP LEVEL MODELS (Exactly as requested)
	local terrainModel = GP.model("island terrain", island)
	local treesModel = GP.model("palm trees", island)
	local caveModel = GP.model("treasure cave entrance", island)
	
	-- ==========================================
	-- 1. ISLAND TERRAIN
	-- ==========================================
	
	-- Ocean Base
	GP.cylinder("OceanBase", 
	    Vector3.new(0, -1 * sY, 0), 
	    Vector3.new(0, 0, 0), 
	    20 * math.max(sX, sZ), colorOcean, "SmoothPlastic", terrainModel)
	
	-- Sand Beach
	-- Shifted slightly forward (-Z)
	GP.cylinder("SandBeach", 
	    Vector3.new(0, -0.1 * sY, -2 * sZ), 
	    Vector3.new(0, 1.5 * sY, -2 * sZ), 
	    16 * math.max(sX, sZ), colorSand, "Sand", terrainModel)
	
	-- Mountain Base (Tier 1)
	GP.taperedCylinder("MountainTier1",
	    Vector3.new(0, 0 * sY, 3 * sZ),
	    Vector3.new(0, 8 * sY, 3 * sZ),
	    14 * math.max(sX, sZ), 11 * math.max(sX, sZ),
	    colorRock, "Slate", terrainModel)
	
	-- Grass Layer 1
	GP.taperedCylinder("GrassTier1",
	    Vector3.new(0, 7.5 * sY, 3 * sZ),
	    Vector3.new(0, 8.5 * sY, 3 * sZ),
	    11.5 * math.max(sX, sZ), 10.5 * math.max(sX, sZ),
	    colorGrass, "Grass", terrainModel)
	
	-- Mountain Mid (Tier 2)
	GP.taperedCylinder("MountainTier2",
	    Vector3.new(0, 8 * sY, 4 * sZ),
	    Vector3.new(0, 15 * sY, 4 * sZ),
	    10 * math.max(sX, sZ), 6 * math.max(sX, sZ),
	    colorRock, "Slate", terrainModel)
	
	-- Grass Layer 2
	GP.taperedCylinder("GrassTier2",
	    Vector3.new(0, 14.5 * sY, 4 * sZ),
	    Vector3.new(0, 15.5 * sY, 4 * sZ),
	    6.5 * math.max(sX, sZ), 5.5 * math.max(sX, sZ),
	    colorGrass, "Grass", terrainModel)
	
	-- Mountain Peak (Tier 3)
	GP.taperedCylinder("MountainTier3",
	    Vector3.new(0, 15 * sY, 5 * sZ),
	    Vector3.new(0, 22 * sY, 5 * sZ),
	    5 * math.max(sX, sZ), 2 * math.max(sX, sZ),
	    colorRock, "Slate", terrainModel)
	
	-- Small Grass Cap
	GP.cylinder("GrassCap",
	    Vector3.new(0, 21.5 * sY, 5 * sZ),
	    Vector3.new(0, 22.5 * sY, 5 * sZ),
	    2.2 * math.max(sX, sZ), colorGrass, "Grass", terrainModel)
	
	-- Waterfall Upper Segment
	GP.axisAlignedBlockFromCorners("WaterfallTop",
	    Vector3.new(-1.5 * sX, 15 * sY, -1.5 * sZ),
	    Vector3.new(1.5 * sX, 21.8 * sY, 4 * sZ),
	    colorWaterfall, "Foil", terrainModel)
	
	-- Waterfall Lower Segment
	GP.axisAlignedBlockFromCorners("WaterfallBottom",
	    Vector3.new(-1.8 * sX, 1 * sY, -6.5 * sZ),
	    Vector3.new(1.8 * sX, 15.5 * sY, -0.5 * sZ),
	    colorWaterfall, "Foil", terrainModel)
	
	-- Waterfall Pool
	GP.cylinder("WaterfallPool",
	    Vector3.new(0, 0.5 * sY, -7 * sZ),
	    Vector3.new(0, 1.6 * sY, -7 * sZ),
	    4 * math.max(sX, sZ), colorOcean, "SmoothPlastic", terrainModel)
	
	-- Scattered Shore Rocks
	local rockPositions = {
	    {pos = Vector3.new(-12 * sX, 0.5 * sY, -5 * sZ), size = 2 * math.max(sX, sZ)},
	    {pos = Vector3.new(-8 * sX, 0.5 * sY, -11 * sZ), size = 1.5 * math.max(sX, sZ)},
	    {pos = Vector3.new(9 * sX, 0.5 * sY, -9 * sZ), size = 1.8 * math.max(sX, sZ)},
	    {pos = Vector3.new(14 * sX, 0.5 * sY, 2 * sZ), size = 2.2 * math.max(sX, sZ)},
	    {pos = Vector3.new(-14 * sX, 0.5 * sY, 4 * sZ), size = 1.6 * math.max(sX, sZ)},
	}
	
	for i, rockData in ipairs(rockPositions) do
	    GP.sphere("ShoreRock_" .. i, rockData.pos, rockData.size, colorRock, "Slate", terrainModel)
	end
	
	
	-- ==========================================
	-- 2. TREASURE CAVE ENTRANCE
	-- ==========================================
	
	-- Cave Void (Arch shape built from a vertical hemisphere)
	-- Center flat face on the ground, pole points up to form the arch.
	local caveH = 7 * sY
	local caveR = 5 * math.max(sX, sZ)
	GP.hemisphere("CaveArchVoid",
	    Vector3.new(0, 0 * sY, -2 * sZ),
	    Vector3.new(0, caveH, -2 * sZ),
	    colorCave, "SmoothPlastic", caveModel)
	
	-- Cave Base Extension (to push it into the mountain)
	GP.cylinder("CaveDepth",
	    Vector3.new(0, 0.5 * sY, -2 * sZ),
	    Vector3.new(0, 0.5 * sY, 3 * sZ),
	    caveR * 0.9, colorCave, "SmoothPlastic", caveModel)
	
	-- Stone Pillar Helper
	local function buildPillar(name, posX, posZ)
	    local pillarGroup = GP.model(name, caveModel)
	    local baseW = 1.8 * sX
	    local baseD = 1.8 * sZ
	    local shaftW = 1.4 * sX
	    local shaftD = 1.4 * sZ
	    
	    -- Base
	    GP.axisAlignedBlockFromCorners("Base",
	        Vector3.new(posX - baseW, 0 * sY, posZ - baseD),
	        Vector3.new(posX + baseW, (1.5 * sY) + 2e-3, posZ + baseD),
	        colorPillar, "Concrete", pillarGroup) -- zf-prevention: vector3_component
	        
	    -- Shaft
	    GP.axisAlignedBlockFromCorners("Shaft",
	        Vector3.new(posX - shaftW, 1 * sY, posZ - shaftD),
	        Vector3.new(posX + shaftW, 6 * sY, posZ + shaftD),
	        colorPillar, "Concrete", pillarGroup)
	        
	    -- Cap
	    GP.axisAlignedBlockFromCorners("Cap",
	        Vector3.new(posX - baseW, 5.5 * sY, posZ - baseD),
	        Vector3.new(posX + baseW, 7 * sY, posZ + baseD),
	        colorPillar, "Concrete", pillarGroup)
	end
	
	-- Pillars flanking the waterfall pool and cave entrance
	-- Left part (-X), Right part (+X)
	buildPillar("leftPillar", -5.5 * sX, -6 * sZ)
	buildPillar("rightPillar", 5.5 * sX, -6 * sZ)
	
	
	-- ==========================================
	-- 3. PALM TREES
	-- ==========================================
	
	local function buildPalmTree(name, rootPos, height, leanVec)
	    local treeGroup = GP.model(name, treesModel)
	    
	    -- Trunk (curved using 3 segments)
	    local p0 = rootPos
	    local p1 = rootPos + Vector3.new(0, height * 0.5, 0) + leanVec * 0.3
	    local p2 = rootPos + Vector3.new(0, height, 0) + leanVec
	    
	    local rBot = 0.6 * math.max(sX, sZ)
	    local rTop = 0.4 * math.max(sX, sZ)
	    
	    GP.taperedCylinder("Trunk1", p0, p1, rBot, (rBot+rTop)/2, colorWood, "Wood", treeGroup)
	    GP.taperedCylinder("Trunk2", p1, p2, (rBot+rTop)/2, rTop, colorWood, "Wood", treeGroup)
	    
	    -- Leaves (clusters of triangular prisms or cones)
	    local leafLen = 2.5 * math.max(sX, sZ)
	    for i = 1, 5 do
	        local angle = (i / 5) * math.pi * 2
	        local dir = Vector3.new(math.cos(angle), -0.2, math.sin(angle)).Unit
	        local leafEnd = p2 + dir * leafLen
	        
	        GP.cone("Leaf_" .. i, p2, leafEnd, 1 * math.max(sX, sZ), colorLeaf, "Grass", treeGroup)
	    end
	    
	    -- Coconuts
	    for i = 1, 3 do
	        local angle = (i / 3) * math.pi * 2 + 0.5
	        local offset = Vector3.new(math.cos(angle), -0.8, math.sin(angle)) * (rTop * 1.5)
	        GP.sphere("Coconut_" .. i, p2 + offset, 0.4 * math.max(sX, sZ), colorWood, "Wood", treeGroup)
	    end
	end
	
	-- Left side trees (-X)
	buildPalmTree("leftTree1", Vector3.new(-8 * sX, 8 * sY, 0 * sZ), 6 * sY, Vector3.new(-2 * sX, 0, -1 * sZ))
	buildPalmTree("leftTree2", Vector3.new(-5 * sX, 15 * sY, 2 * sZ), 5 * sY, Vector3.new(-1 * sX, 0, -1 * sZ))
	
	-- Right side trees (+X)
	buildPalmTree("rightTree1", Vector3.new(9 * sX, 8 * sY, 1 * sZ), 5 * sY, Vector3.new(2 * sX, 0, 1 * sZ))
	buildPalmTree("rightTree2", Vector3.new(5 * sX, 15 * sY, 3 * sZ), 4.5 * sY, Vector3.new(1.5 * sX, 0, 0))
	buildPalmTree("rightTree3", Vector3.new(12 * sX, 4 * sY, -3 * sZ), 5.5 * sY, Vector3.new(2 * sX, 0, -2 * sZ))
	
	-- Back tree (+Z)
	buildPalmTree("backTree", Vector3.new(0 * sX, 15 * sY, 8 * sZ), 5 * sY, Vector3.new(0, 0, 2 * sZ))
	
	island.Parent = targetContainer
	-- reposition
	for _, part in targetContainer:GetDescendants() do
		if part:IsA("BasePart") then
			part.CFrame -= Vector3.yAxis * parameters.Size.Y / 2
		end
	end
	for _, model in targetContainer:GetDescendants() do
		if model:IsA("Model") then
			model.WorldPivot -= Vector3.yAxis * parameters.Size.Y / 2
		end
	end

	-- Stop timer when generation completes
	local timeElapsed = tick() - startTime
	startTime = 0
	if timeElapsed > 3 and script:IsDescendantOf(game) then
		print("[ProceduralModel] " .. script:GetFullName() .. " rendering completed")
	end

end

return PirateIsland
